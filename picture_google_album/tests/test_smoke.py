"""Offline smoke tests for picture_google_album (no network)."""

from __future__ import annotations

import os
import time

import server

SAMPLE_PAGE = (
    '<meta property="og:title" content="Family &amp; Friends">'
    'AF_initDataCallback({data:[["AF1QipAbc-123",'
    '["https://lh3.googleusercontent.com/pw/AAAA",1600,1200,null],'
    "1618858980000,null],"
    '["AF1QipDef_456",'
    '["https://lh3.googleusercontent.com/pw/BBBB",900,1600,null],'
    "1618900000000,null]]});"
)


def test_empty_options_returns_friendly_error():
    out = server.fetch({}, {}, ctx={})
    assert out["url"] is None
    assert "cell editor" in out["error"]


def test_share_url_normalisation():
    assert (
        server._share_url("https://photos.app.goo.gl/Xy9")
        == "https://photos.app.goo.gl/Xy9"
    )
    assert server._share_url("photos.google.com/share/AF1?key=k") == (
        "https://photos.google.com/share/AF1?key=k"
    )
    assert server._share_url("Xy9") == "https://photos.app.goo.gl/Xy9"
    assert server._share_url("") == ""


def test_parse_photos_rich_entries():
    photos = server._parse_photos(SAMPLE_PAGE)
    assert len(photos) == 2
    assert photos[0]["id"] == "AF1QipAbc-123"
    assert photos[0]["width"] == 1600
    assert photos[0]["taken_ms"] == 1618858980000
    assert server._parse_title(SAMPLE_PAGE) == "Family & Friends"


def test_parse_photos_rich_entries_2026_nested_arrays():
    # Mid-2026 page shape: nested arrays inside the media descriptor,
    # verbatim structure from a real share page.
    page = (
        '[["AF1QipPY5sWHzRcBbIjsO4oAJveQm2AFvxA8o_sbf2Jo",'
        '["https://lh3.googleusercontent.com/pw/AP1GczN3REph",4032,2268,'
        "null,null,null,null,null,[null,null,1],[9073751]],"
        '1735427730483,"T1TGVJ9_fE_p-Bv0MvMfSVrnW-Q",39600000]]'
    )
    photos = server._parse_photos(page)
    assert len(photos) == 1
    assert photos[0]["id"] == "AF1QipPY5sWHzRcBbIjsO4oAJveQm2AFvxA8o_sbf2Jo"
    assert photos[0]["width"] == 4032
    assert photos[0]["height"] == 2268
    assert photos[0]["taken_ms"] == 1735427730483


def test_parse_photos_fallback_urls_only():
    page = '["https://lh3.googleusercontent.com/pw/CCCC",800,600,'
    photos = server._parse_photos(page)
    assert len(photos) == 1
    assert photos[0]["id"] is None
    assert photos[0]["base"].endswith("CCCC")


def test_orientation_and_display_url():
    photos = server._parse_photos(SAMPLE_PAGE)
    landscape = server._filter_orientation(photos, "landscape")
    portrait = server._filter_orientation(photos, "portrait")
    assert [p["base"] for p in landscape] == [
        "https://lh3.googleusercontent.com/pw/AAAA"
    ]
    assert [p["base"] for p in portrait] == [
        "https://lh3.googleusercontent.com/pw/BBBB"
    ]
    assert server._display_url(photos[0]) == (
        "https://lh3.googleusercontent.com/pw/AAAA=w1600-h1200"
    )


def test_fetch_uses_cached_manifest(tmp_path, monkeypatch):
    def boom(url):
        return "", "", "should not fetch, manifest is cached"

    monkeypatch.setattr(server, "_get_page", boom)
    link = "https://photos.app.goo.gl/Xy9"
    manifest = {
        "schema": server.MANIFEST_SCHEMA,
        "album": "Cached",
        "photos": server._parse_photos(SAMPLE_PAGE),
        "fetched_at": 0,
    }
    cache = tmp_path / f"manifest_{server._cache_key(link)}.json"
    server._write_cache(cache, manifest)

    out = server.fetch(
        {"album": link, "mode": "sequential"}, {}, ctx={"data_dir": str(tmp_path)}
    )
    assert out["stream"] == "Cached"
    assert out["count"] == 2
    assert out["index"] == 1
    assert out["url"].startswith(f"/plugins/picture_google_album/photo/{server._cache_key(link)}/")
    assert out["date"].startswith("2021-04-19")

    out2 = server.fetch(
        {"album": link, "mode": "sequential"}, {}, ctx={"data_dir": str(tmp_path)}
    )
    assert out2["index"] == 2
    out3 = server.fetch(
        {"album": link, "mode": "sequential"}, {}, ctx={"data_dir": str(tmp_path)}
    )
    assert out3["index"] == 1  # wraps


# Verbatim shape from a real share page (photo entry then video entry).
# The video's trailing metadata object carries protobuf field 76647426
# (duration + stream info); photo entries never have that key.
VIDEO_PAGE = (
    '[["AF1QipPhoto111",'
    '["https://lh3.googleusercontent.com/pw/PHOTO",4000,3000,'
    "null,null,null,null,null,[null,null,1],[10066836],2],"
    '1535348376000,"5pSCFkAMa0JJcZrcq0BekVBLHS0",32400000,1565370026893,'
    '["AF1QipAlbum"],[[2],[19],[22]],2,'
    '{"15":15110,"101428965":[0,"vddo73h1"]}],'
    '["AF1QipVideo222",'
    '["https://lh3.googleusercontent.com/pw/VIDEO",1080,1920,'
    "null,null,null,null,null,[null,null,1]],"
    '1584355524000,"sip8Y0vN3BHtqXQt60FbuMIfFio",-25200000,'
    '["AF1QipAlbum"],[[2],[19],[22]],2,'
    '{"15":419943,"76647426":[null,null,null,null,null,4]}]]'
)


def test_parse_photos_flags_videos():
    photos = server._parse_photos(VIDEO_PAGE)
    assert len(photos) == 2
    by_id = {p["id"]: p for p in photos}
    assert by_id["AF1QipPhoto111"]["is_video"] is False
    assert by_id["AF1QipVideo222"]["is_video"] is True


def test_fetch_skips_videos_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(
        server, "_get_page", lambda url: ("", "", "no network in tests")
    )
    link = "https://photos.app.goo.gl/Vid1"
    manifest = {
        "schema": server.MANIFEST_SCHEMA,
        "album": "Mixed",
        "photos": server._parse_photos(VIDEO_PAGE),
        "fetched_at": 0,
    }
    cache = tmp_path / f"manifest_{server._cache_key(link)}.json"
    server._write_cache(cache, manifest)

    out = server.fetch({"album": link}, {}, ctx={"data_dir": str(tmp_path)})
    assert out["count"] == 1
    assert out["url"].endswith("/AF1QipPhoto111")

    out = server.fetch(
        {"album": link, "include_videos": True}, {}, ctx={"data_dir": str(tmp_path)}
    )
    assert out["count"] == 2


def test_fetch_errors_when_album_is_all_videos(tmp_path, monkeypatch):
    monkeypatch.setattr(
        server, "_get_page", lambda url: ("", "", "no network in tests")
    )
    link = "https://photos.app.goo.gl/Vid2"
    photos = [p for p in server._parse_photos(VIDEO_PAGE) if p["is_video"]]
    manifest = {
        "schema": server.MANIFEST_SCHEMA,
        "album": "Videos only",
        "photos": photos,
        "fetched_at": 0,
    }
    cache = tmp_path / f"manifest_{server._cache_key(link)}.json"
    server._write_cache(cache, manifest)

    out = server.fetch({"album": link}, {}, ctx={"data_dir": str(tmp_path)})
    assert out["url"] is None
    assert "videos" in out["error"]


# Trimmed real page shape: the album payload is one of several
# AF_initDataCallback blocks; [_, entries, next_page_token, album_meta].
JSON_PAGE = (
    "<html>AF_initDataCallback({key: 'ds:0', hash: '1', data:[1,2,3,4]"
    ", sideChannel: {}});"
    "AF_initDataCallback({key: 'ds:1', hash: '2', data:[null,"
    '[["AF1QipJson1",'
    '["https://lh3.googleusercontent.com/pw/J1",4032,2268,null,'
    '[null,null,1],[9073751]],1735427730483,"tok1",39600000,'
    '{"15":15110}],'
    '["AF1QipJson2",'
    '["https://lh3.googleusercontent.com/pw/J2",1080,1920],'
    '1735427730000,"tok2",39600000,'
    '{"15":419943,"76647426":[null,null,null,null,null,4]}]],'
    '"",["AF1QipAlbumMeta","JSON Album"]], sideChannel: {}});'
)


def test_photos_from_page_json_payload():
    photos, title = server._photos_from_page(JSON_PAGE, "")
    assert title == "JSON Album"
    assert len(photos) == 2
    by_id = {p["id"]: p for p in photos}
    assert by_id["AF1QipJson1"]["width"] == 4032
    assert by_id["AF1QipJson1"]["taken_ms"] == 1735427730483
    assert by_id["AF1QipJson1"]["is_video"] is False
    assert by_id["AF1QipJson2"]["is_video"] is True


def test_share_context():
    tok, key = server._share_context(
        "https://photos.google.com/share/AF1QipShare?key=SECRET"
    )
    assert tok == "AF1QipShare"
    assert key == "SECRET"
    assert server._share_context("") == (None, None)
    assert server._share_context("https://photos.google.com/") == (None, None)


def test_photos_from_page_follows_continuation_token(monkeypatch):
    page = JSON_PAGE.replace('"",["AF1QipAlbumMeta"', '"TOKEN1",["AF1QipAlbumMeta"')
    calls = []

    def fake_fetch(share_token, auth_key, page_token):
        calls.append((share_token, auth_key, page_token))
        entry = [
            "AF1QipJson3",
            ["https://lh3.googleusercontent.com/pw/J3", 800, 600],
            1735427731000,
        ]
        return [entry], None, None

    monkeypatch.setattr(server, "_fetch_album_page", fake_fetch)
    photos, _ = server._photos_from_page(
        page, "https://photos.google.com/share/AF1QipShare?key=SECRET"
    )
    assert calls == [("AF1QipShare", "SECRET", "TOKEN1")]
    assert [p["id"] for p in photos] == ["AF1QipJson1", "AF1QipJson2", "AF1QipJson3"]


def test_photos_from_page_pagination_error_keeps_partial(monkeypatch):
    page = JSON_PAGE.replace('"",["AF1QipAlbumMeta"', '"TOKEN1",["AF1QipAlbumMeta"')
    monkeypatch.setattr(
        server, "_fetch_album_page", lambda *a: ([], None, "network down")
    )
    photos, _ = server._photos_from_page(
        page, "https://photos.google.com/share/AF1QipShare?key=SECRET"
    )
    assert len(photos) == 2  # embedded photos survive the failed page fetch


def test_fetch_end_to_end_json_page(tmp_path, monkeypatch):
    monkeypatch.setattr(
        server,
        "_get_page",
        lambda url: (JSON_PAGE, "https://photos.google.com/share/AF1QipShare", None),
    )
    out = server.fetch(
        {"album": "https://photos.app.goo.gl/Json1"},
        {},
        ctx={"data_dir": str(tmp_path)},
    )
    assert out["stream"] == "JSON Album"
    assert out["count"] == 1  # the video is excluded by default
    assert out["url"].endswith("/AF1QipJson1")


def test_stale_schema_manifest_is_refetched(tmp_path, monkeypatch):
    # Pre-``is_video`` caches must not satisfy the load; the widget
    # refetches so videos can't slip through for the rest of the TTL.
    fetched = {"n": 0}

    def fake_get(url):
        fetched["n"] += 1
        return SAMPLE_PAGE, "https://photos.google.com/share/AF1Old?key=k", None

    monkeypatch.setattr(server, "_get_page", fake_get)
    link = "https://photos.app.goo.gl/Old1"
    manifest = {
        "album": "Old",
        "photos": server._parse_photos(SAMPLE_PAGE),
        "fetched_at": 0,
    }
    cache = tmp_path / f"manifest_{server._cache_key(link)}.json"
    server._write_cache(cache, manifest)

    out = server.fetch({"album": link}, {}, ctx={"data_dir": str(tmp_path)})
    assert fetched["n"] == 1
    assert out["count"] == 2


def test_options_panel_is_short_and_keeps_saved_cells() -> None:
    """The essentials up front, fine-tuning under More options and last;
    no option, choice value or default a saved cell holds has changed."""
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    m = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
    opts = m["cell_options"]
    by = {o["name"]: o for o in opts}
    always = [o["name"] for o in opts if not o.get("show_if") and not o.get("advanced")]
    assert always == ["album", "mode", "orientation", "scale"]
    first_adv = next(i for i, o in enumerate(opts) if o.get("advanced"))
    assert all(o.get("advanced") for o in opts[first_adv:])
    for o in opts:
        assert ":" not in o["label"] and "(" not in o["label"], o["label"]
    old = json.loads(
        (root / "tests" / "options_v0_3_0.json").read_text(encoding="utf-8")
    )
    assert set(old) <= set(by)
    assert set(by) - set(old) == {
        "pair_gap", "pair_divider", "pinned_asset",
        "show_date", "date_format", "show_album", "caption_position", "caption_size",
        "show_location",
    }
    # Location asks Google one more question per photo, so it starts off.
    assert by["show_location"]["default"] is False
    assert by["show_location"]["show_if"]["show_caption"] is True
    # The caption's parts are on by default and sit under the Caption switch,
    # so a saved cell shows what it showed and one with Caption off stays bare.
    for name in ("show_date", "show_album"):
        assert by[name]["default"] is True
        assert by[name]["show_if"]["show_caption"] is True
    assert by["caption_position"]["default"] == "bottom-left"
    assert by["caption_size"]["default"] == "small"
    for name, was in old.items():
        o = by[name]
        values = [c["value"] for c in o.get("choices", [])]
        if name == "orientation":
            # Auto and Match the frame lead the list; the default stays Any, and
            # every value a saved cell can hold is still there, in order.
            assert values[:2] == ["auto", "frame"] and o["default"] == "any"
            values = values[2:]
        else:
            assert o.get("default") == was["default"], name
        # The album link became a textarea (several links, one per line);
        # it still saves a plain string, so old cells load unchanged.
        types = {"string", "textarea"} if name == "album" else {was["type"]}
        assert o["type"] in types, name
        assert values[: len(was["values"])] == was["values"], name
    assert "—" not in json.dumps(m, ensure_ascii=False)


def _mk(n, w, h):
    return {"id": f"id{n}", "base": f"https://lh3.googleusercontent.com/pw/{n}",
            "width": w, "height": h, "taken_ms": None, "is_video": False}


def test_pick_split_mate_has_same_shape(monkeypatch):
    photos = [_mk("L1", 1600, 900), _mk("P1", 900, 1600), _mk("P2", 900, 1600)]
    monkeypatch.setattr(server.random, "randrange", lambda n: 1)  # P1
    photo, mate, idx = server._pick_split(photos)
    assert photo["id"] == "idP1" and mate["id"] == "idP2" and idx == 2


def test_pick_split_mate_is_never_the_same_image():
    dup = _mk("P1", 900, 1600)
    photos = [dup, dict(dup), _mk("P2", 900, 1600)]  # same image listed twice
    for _ in range(100):
        photo, mate, _i = server._pick_split(photos)
        assert mate is not None and mate["base"] != photo["base"]


def test_pick_split_alone_without_mate_or_for_square():
    photos = [_mk("L1", 1600, 900), _mk("P1", 900, 1600), _mk("S1", 1000, 1000), _mk("S2", 1000, 1000)]
    for _ in range(100):
        photo, mate, _i = server._pick_split(photos)
        assert mate is None, photo["id"]


def test_fetch_splitview_returns_mate(tmp_path):
    link = "https://photos.app.goo.gl/Xy9"
    photos = [_mk(f"P{i}", 900, 1600) for i in range(3)]
    manifest = {"schema": server.MANIFEST_SCHEMA, "album": "A", "photos": photos, "fetched_at": 0}
    server._write_cache(tmp_path / f"manifest_{server._cache_key(link)}.json", manifest)
    ctx = {"data_dir": str(tmp_path)}
    out = server.fetch({"album": link, "orientation": "splitview"}, {}, ctx=ctx)
    assert out["url2"] and out["url"] != out["url2"] and out["count"] == 3
    out = server.fetch({"album": link, "orientation": "portrait"}, {}, ctx=ctx)
    assert out["url2"] is None
    out = server.fetch({"album": link, "orientation": "splitview", "mode": "sequential"}, {}, ctx=ctx)
    assert out["url2"] is None and out["index"] == 1


def test_display_url_covers_the_cell_without_enlarging():
    photo = {"base": "https://lh3.googleusercontent.com/pw/AAAA", "width": 6000, "height": 4000}
    # A 4K cell gets a photo just covering it (fit inside the box = cover).
    assert server._display_url(photo, (3840, 2160)).endswith("=w3840-h2560")
    # A small e-paper cell gets a small photo.
    assert server._display_url(photo, (800, 480)).endswith("=w800-h534")
    # A photo smaller than the cell is never enlarged.
    small = {"base": "https://lh3.googleusercontent.com/pw/CCCC", "width": 1600, "height": 1200}
    assert server._display_url(small, (3840, 2160)).endswith("=w1600-h1200")


def test_fetch_sizes_photos_to_the_cell(tmp_path, monkeypatch):
    link = "https://photos.app.goo.gl/Xy9"
    manifest = {
        "schema": server.MANIFEST_SCHEMA,
        "album": "Cached",
        "photos": server._parse_photos(SAMPLE_PAGE),
        "fetched_at": 0,
    }
    server._write_cache(tmp_path / f"manifest_{server._cache_key(link)}.json", manifest)
    ctx = {"data_dir": str(tmp_path), "cell_w": 800, "cell_h": 480}
    out = server.fetch({"album": link, "mode": "sequential"}, {}, ctx=ctx)
    # The page gets the proxy route, carrying the cell; the route sizes the
    # lh3 request (see test_photo_route_sizes_the_lh3_request_to_the_cell).
    assert out["url"].endswith("?cw=800&ch=480")
    # Without a cell size the request carries none.
    out = server.fetch({"album": link, "mode": "sequential"}, {}, ctx={"data_dir": str(tmp_path)})
    assert "?" not in out["url"]


def test_manifest_lets_lineups_draw_another_photo():
    import json
    from pathlib import Path

    manifest = json.loads((Path(server.__file__).parent / "plugin.json").read_text())
    assert manifest["lineups"] == {
        "pin_option": "pinned_asset",
        "noun": "photos",
        "draw": True,
    }


# ----- photos served through the widget's own route ---------------------

import pytest  # noqa: E402

GOOD_JPEG = b"\xff\xd8\xff\xe0" + b"photo-bytes" * 20
ALBUM_LINK = "https://photos.app.goo.gl/Xy9"


def _seed_manifest(data_dir, photos=None):
    manifest = {
        "schema": server.MANIFEST_SCHEMA,
        "album": "Cached",
        "photos": photos or server._parse_photos(SAMPLE_PAGE),
        "fetched_at": 0,
    }
    server._write_cache(data_dir / f"manifest_{server._cache_key(ALBUM_LINK)}.json", manifest)


class _Registry:
    def __init__(self, data_dir):
        self._plugin = type("P", (), {"data_dir": data_dir})()

    def get(self, plugin_id):
        return self._plugin if plugin_id == "picture_google_album" else None


@pytest.fixture
def client(tmp_path, monkeypatch):
    flask = pytest.importorskip("flask")
    app = flask.Flask(__name__)
    app.config["PLUGIN_REGISTRY"] = _Registry(tmp_path)
    app.register_blueprint(server.blueprint(), url_prefix="/plugins/picture_google_album")
    monkeypatch.setattr(server, "_sleep", lambda s: None)
    _seed_manifest(tmp_path)
    return app.test_client()


class _Upstream:
    """Stands in for the lh3 opener: replays one outcome per call."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.urls = []

    def open(self, req, timeout=None):
        self.urls.append(req.full_url)
        out = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(out, Exception):
            raise out
        import io

        return io.BytesIO(out)


def _http_error(code):
    import urllib.error

    return urllib.error.HTTPError("https://lh3.googleusercontent.com/x", code, "x", {}, None)


def _photo_path(key="AF1QipAbc-123", query=""):
    return f"/plugins/picture_google_album/photo/{server._cache_key(ALBUM_LINK)}/{key}{query}"


def test_fetch_returns_the_proxied_url_for_both_photos(tmp_path):
    photos = [_mk(f"P{i}", 900, 1600) for i in range(3)]
    _seed_manifest(tmp_path, photos)
    ctx = {"data_dir": str(tmp_path), "cell_w": 480, "cell_h": 800}
    out = server.fetch({"album": ALBUM_LINK, "orientation": "splitview"}, {}, ctx=ctx)
    root = f"/plugins/picture_google_album/photo/{server._cache_key(ALBUM_LINK)}/"
    for u in (out["url"], out["url2"]):
        assert u.startswith(root) and u.endswith("?cw=480&ch=800")
        assert "googleusercontent" not in u


def test_photo_route_serves_the_manifest_photo(client, monkeypatch):
    up = _Upstream(GOOD_JPEG)
    monkeypatch.setattr(server, "_OPENER", up)
    r = client.get(_photo_path())
    assert r.status_code == 200
    assert r.data == GOOD_JPEG
    assert r.mimetype == "image/jpeg"
    assert "max-age" in r.headers["Cache-Control"]
    assert up.urls == ["https://lh3.googleusercontent.com/pw/AAAA=w1600-h1200"]


def test_photo_route_sizes_the_lh3_request_to_the_cell(client, monkeypatch):
    up = _Upstream(GOOD_JPEG)
    monkeypatch.setattr(server, "_OPENER", up)
    assert client.get(_photo_path(query="?cw=800&ch=480")).status_code == 200
    assert up.urls == ["https://lh3.googleusercontent.com/pw/AAAA=w800-h600"]


def test_photo_route_retries_then_succeeds(client, monkeypatch):
    import urllib.error

    up = _Upstream(
        urllib.error.URLError("reset"), _http_error(503), GOOD_JPEG
    )
    monkeypatch.setattr(server, "_OPENER", up)
    r = client.get(_photo_path())
    assert r.status_code == 200 and r.data == GOOD_JPEG
    assert len(up.urls) == 3


def test_photo_route_retries_429_and_timeouts(client, monkeypatch):
    up = _Upstream(_http_error(429), TimeoutError("slow"), GOOD_JPEG)
    monkeypatch.setattr(server, "_OPENER", up)
    assert client.get(_photo_path()).status_code == 200
    assert len(up.urls) == 3


def test_photo_route_gives_up_with_an_error_status(client, monkeypatch):
    up = _Upstream(_http_error(503))
    monkeypatch.setattr(server, "_OPENER", up)
    r = client.get(_photo_path())
    assert r.status_code == 502
    assert len(up.urls) == server.PHOTO_TRIES
    assert r.headers["Cache-Control"] == "no-store"


def test_photo_route_does_not_retry_a_missing_photo(client, monkeypatch):
    up = _Upstream(_http_error(404))
    monkeypatch.setattr(server, "_OPENER", up)
    assert client.get(_photo_path()).status_code == 502
    assert len(up.urls) == 1


def test_photo_route_rejects_a_non_image_answer(client, monkeypatch):
    up = _Upstream(b"<html>consent</html>")
    monkeypatch.setattr(server, "_OPENER", up)
    assert client.get(_photo_path()).status_code == 502


def test_photo_route_caches_the_bytes(client, monkeypatch, tmp_path):
    up = _Upstream(GOOD_JPEG)
    monkeypatch.setattr(server, "_OPENER", up)
    assert client.get(_photo_path()).data == GOOD_JPEG
    assert client.get(_photo_path()).data == GOOD_JPEG
    assert len(up.urls) == 1
    # A different size is a different photo.
    client.get(_photo_path(query="?cw=100&ch=100"))
    assert len(up.urls) == 2
    # Past the TTL it is fetched again.
    for f in (tmp_path / "photos").iterdir():
        os.utime(f, (0, 0))
    client.get(_photo_path())
    assert len(up.urls) == 3


def test_photo_route_rejects_unknown_ids(client, monkeypatch):
    up = _Upstream(GOOD_JPEG)
    monkeypatch.setattr(server, "_OPENER", up)
    album = server._cache_key(ALBUM_LINK)
    for path in (
        _photo_path("AF1QipNotInTheAlbum"),
        f"/plugins/picture_google_album/photo/{'0' * 16}/AF1QipAbc-123",  # unknown album
        "/plugins/picture_google_album/photo/../AF1QipAbc-123",
        f"/plugins/picture_google_album/photo/{album}/https%3A%2F%2Fevil.example%2Fa.jpg",
        f"/plugins/picture_google_album/photo/{album}/..%2Fmanifest",
        f"/plugins/picture_google_album/photo/..%2F..%2Fetc/AF1QipAbc-123",
    ):
        assert client.get(path).status_code == 404, path
    assert up.urls == []  # nothing was fetched for any of them


def test_photo_route_only_fetches_google_hosts(client, monkeypatch, tmp_path):
    up = _Upstream(GOOD_JPEG)
    monkeypatch.setattr(server, "_OPENER", up)
    evil = [
        {"id": "AF1QipEvil", "base": "https://evil.example/pw/AAAA", "width": 10, "height": 10},
        {"id": "AF1QipEvil2", "base": "https://lh3.googleusercontent.com.evil.example/x", "width": 10, "height": 10},
        {"id": "AF1QipEvil3", "base": "http://lh3.googleusercontent.com/x", "width": 10, "height": 10},
    ]
    _seed_manifest(tmp_path, evil)
    for p in evil:
        assert client.get(_photo_path(p["id"])).status_code == 404
    assert up.urls == []


def test_redirects_leaving_google_are_refused():
    handler = server._GoogleRedirects()
    req = server.urllib.request.Request("https://lh3.googleusercontent.com/pw/AAAA")
    import urllib.error

    with pytest.raises(urllib.error.URLError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://169.254.169.254/latest")


def test_photo_route_is_render_safe_and_has_no_index():
    assert server.RENDER_SAFE_ENDPOINTS == ("picture_google_album_photos.photo",)
    flask = pytest.importorskip("flask")
    app = flask.Flask(__name__)
    app.register_blueprint(server.blueprint(), url_prefix="/plugins/picture_google_album")
    rules = {r.rule for r in app.url_map.iter_rules()}
    assert "/plugins/picture_google_album/" not in rules
    assert "picture_google_album_photos.photo" in {r.endpoint for r in app.url_map.iter_rules()}


# ----- Lineups items and pin ------------------------------------------

LINK = "https://photos.app.goo.gl/Xy9"


def _cache_album(tmp_path, photos):
    manifest = {
        "schema": server.MANIFEST_SCHEMA,
        "album": "Trip",
        "photos": photos,
        "fetched_at": 0,
    }
    server._write_cache(tmp_path / f"manifest_{server._cache_key(LINK)}.json", manifest)


def _no_network(monkeypatch):
    def boom(url):
        raise AssertionError("must not fetch")

    monkeypatch.setattr(server, "_get_page", boom)


def test_lineup_items_list_cached_photos_with_small_thumbs(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _cache_album(tmp_path, server._parse_photos(SAMPLE_PAGE))
    ctx = {"data_dir": str(tmp_path), "cell_w": 800, "cell_h": 480}
    items = server.lineup_items({"album": LINK}, ctx=ctx)
    assert [i["key"] for i in items] == ["AF1QipAbc-123", "AF1QipDef_456"]
    # Previews come through the widget's own route, as the photo does.
    assert items[0]["thumb"] == server._proxy_url(LINK, {"id": "AF1QipAbc-123"}, (320, 320))
    assert items[0]["thumb"].startswith("/plugins/picture_google_album/photo/")
    assert items[0]["label"] == "2021-04-19"
    assert server.lineup_item_count({"album": LINK}, ctx=ctx) == 2


def test_lineup_items_follow_orientation_and_videos(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    photos = server._parse_photos(SAMPLE_PAGE) + [
        {**_mk(9, 1920, 1080), "is_video": True}
    ]
    _cache_album(tmp_path, photos)
    ctx = {"data_dir": str(tmp_path)}
    keys = lambda o: [i["key"] for i in server.lineup_items({"album": LINK, **o}, ctx=ctx)]  # noqa: E731
    assert keys({"orientation": "portrait"}) == ["AF1QipDef_456"]
    assert keys({"orientation": "landscape"}) == ["AF1QipAbc-123"]
    assert keys({"orientation": "landscape", "include_videos": True}) == ["AF1QipAbc-123", "id9"]
    assert server.lineup_item_count({"album": LINK, "orientation": "square"}, ctx=ctx) is None


def test_lineup_items_without_a_cached_album_do_not_wait(tmp_path, monkeypatch):
    import threading

    release = threading.Event()

    def slow(url):
        release.wait(5)
        return "", "", "offline"

    monkeypatch.setattr(server, "_get_page", slow)
    monkeypatch.setattr(server, "LINEUP_LOAD_BUDGET_S", 0.05)
    ctx = {"data_dir": str(tmp_path)}
    assert server.lineup_items({"album": LINK}, ctx=ctx) == []
    # A second listing while the first load is still running does not pile on.
    assert server.lineup_items({"album": LINK}, ctx=ctx) == []
    release.set()
    assert server.lineup_items({}, ctx=ctx) == []
    assert server.lineup_items({"album": LINK}) == []
    assert server.lineup_item_count({"album": LINK}, ctx={}) is None


def test_lineup_items_uncached_album_loads_within_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_get_page", lambda url: (SAMPLE_PAGE, url, None))
    ctx = {"data_dir": str(tmp_path)}
    assert len(server.lineup_items({"album": LINK}, ctx=ctx)) == 2
    assert (tmp_path / f"manifest_{server._cache_key(LINK)}.json").exists()


def test_legacy_photos_without_an_id_get_a_stable_key(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    legacy = {**_mk(1, 800, 600), "id": None}
    _cache_album(tmp_path, [legacy])
    ctx = {"data_dir": str(tmp_path)}
    key = server.lineup_items({"album": LINK}, ctx=ctx)[0]["key"]
    assert key == server._photo_key(legacy) and key.startswith("u")
    out = server.fetch({"album": LINK, "pinned_asset": key}, {}, ctx=ctx)
    assert out["url"] == server._proxy_url(LINK, legacy, None)


def test_pinned_asset_shows_that_photo_and_leaves_the_cursor(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _cache_album(tmp_path, [_mk(n, 1600, 1200) for n in range(4)])
    ctx = {"data_dir": str(tmp_path), "cell_w": 800, "cell_h": 480}
    seq = {"album": LINK, "mode": "sequential"}
    assert server.fetch(seq, {}, ctx=ctx)["index"] == 1
    idx_file = tmp_path / f".seq_idx_{server._cache_key(LINK)}"
    assert idx_file.read_text() == "0"

    out = server.fetch({**seq, "pinned_asset": "id3"}, {}, ctx=ctx)
    assert out["id"] == "id3" and out["index"] == 4 and out["count"] == 4
    assert out["url"] == server._proxy_url(LINK, {"id": "id3"}, (800, 480))  # sized to the cell
    assert out["url2"] is None
    assert idx_file.read_text() == "0"
    assert server.fetch(seq, {}, ctx=ctx)["index"] == 2  # rotation carries on


def test_pinned_asset_in_random_mode_is_not_random(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _cache_album(tmp_path, [_mk(n, 1600, 1200) for n in range(6)])
    opts = {"album": LINK, "mode": "random", "pinned_asset": "id2"}
    ids = {server.fetch(opts, {}, ctx={"data_dir": str(tmp_path)})["id"] for _ in range(8)}
    assert ids == {"id2"}


def test_unknown_pin_falls_back_to_normal_rotation(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _cache_album(tmp_path, [_mk(n, 1600, 1200) for n in range(3)])
    opts = {"album": LINK, "mode": "sequential", "pinned_asset": "gone"}
    out = server.fetch(opts, {}, ctx={"data_dir": str(tmp_path)})
    assert out["id"] == "id0" and out["index"] == 1 and out["count"] == 3
    assert server.fetch({**opts, "pinned_asset": "  "}, {}, ctx={"data_dir": str(tmp_path)})["index"] == 2


# ----- several albums in one cell ---------------------------------------

LINK_A = "https://photos.app.goo.gl/AlbumA"
LINK_B = "https://photos.app.goo.gl/AlbumB"


def _cache_named(tmp_path, link, title, photos):
    manifest = {"schema": server.MANIFEST_SCHEMA, "album": title, "photos": photos, "fetched_at": 0}
    server._write_cache(tmp_path / f"manifest_{server._cache_key(link)}.json", manifest)


def test_share_urls_split_on_lines_commas_and_spaces():
    raw = f" {LINK_A}\n\nphotos.google.com/share/AF1?key=k , Xy9  {LINK_A}\r\n"
    assert server._share_urls(raw) == [
        LINK_A,
        "https://photos.google.com/share/AF1?key=k",
        "https://photos.app.goo.gl/Xy9",
    ]
    assert server._share_urls(f"  {LINK_A}  ") == [LINK_A]
    assert server._share_urls("") == [] and server._share_urls(None) == []


def test_parse_keeps_the_content_hash_for_dedupe():
    photos, _ = server._photos_from_page(JSON_PAGE, "")
    assert "dedup_key" not in photos[0]  # "tok1" is too short to be a hash
    entry = ["AF1QipX", ["https://lh3.googleusercontent.com/pw/X", 800, 600], 1, "7LkuNX54bkkDmvdyxric9R2V65U"]
    assert server._photo_from_entry(entry)["dedup_key"] == "7LkuNX54bkkDmvdyxric9R2V65U"


def test_union_dedupes_across_albums(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    shared = _mk("S", 1600, 1200)
    same_file = {**_mk("S2", 1600, 1200), "dedup_key": "H" * 27}
    _cache_named(tmp_path, LINK_A, "Alpha", [_mk("A1", 1600, 1200), shared, {**_mk("A2", 1600, 1200), "dedup_key": "H" * 27}])
    _cache_named(tmp_path, LINK_B, "Beta", [shared, same_file, _mk("B1", 900, 1600)])
    opts = {"album": f"{LINK_A}\n{LINK_B}", "mode": "sequential"}
    ctx = {"data_dir": str(tmp_path)}
    seen = [server.fetch(opts, {}, ctx=ctx) for _ in range(4)]
    assert [o["id"] for o in seen] == ["idA1", "idS", "idA2", "idB1"]
    assert {o["count"] for o in seen} == {4}
    # Caption names each photo's own album, and the photo is served from it.
    assert [o["stream"] for o in seen] == ["Alpha", "Alpha", "Alpha", "Beta"]
    assert seen[3]["url"] == server._proxy_url(LINK_B, {"id": "idB1"}, None)
    assert seen[0]["url"] == server._proxy_url(LINK_A, {"id": "idA1"}, None)
    assert server.fetch(opts, {}, ctx=ctx)["id"] == "idA1"  # wraps


def test_random_draw_makes_every_photo_equally_likely(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _cache_named(tmp_path, LINK_A, "Big", [_mk(f"A{n}", 1600, 1200) for n in range(9)])
    _cache_named(tmp_path, LINK_B, "Small", [_mk("B0", 1600, 1200)])
    pools = []
    monkeypatch.setattr(server.random, "choice", lambda seq: pools.append(list(seq)) or seq[0])
    out = server.fetch({"album": f"{LINK_A},{LINK_B}"}, {}, ctx={"data_dir": str(tmp_path)})
    # One flat pool of all ten photos: the small album's photo is 1 in 10,
    # not 1 in 2 as a per-album draw would make it.
    assert len(pools) == 1 and len(pools[0]) == 10
    assert len({p["id"] for p in pools[0]}) == 10
    assert out["count"] == 10


def test_one_failing_album_does_not_blank_the_cell(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_get_page", lambda url: ("", "", "Google returned HTTP 404 for the share link."))
    _cache_named(tmp_path, LINK_A, "Alpha", [_mk("A1", 1600, 1200)])
    ctx = {"data_dir": str(tmp_path)}
    out = server.fetch({"album": f"{LINK_A}\n{LINK_B}"}, {}, ctx=ctx)
    assert out["id"] == "idA1" and out["count"] == 1 and out["stream"] == "Alpha"
    both_bad = server.fetch({"album": f"{LINK_B} https://photos.app.goo.gl/Gone"}, {}, ctx=ctx)
    assert both_bad["url"] is None and "HTTP 404" in both_bad["error"]


def test_single_link_keeps_its_cursor_file(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _cache_named(tmp_path, LINK_A, "Alpha", [_mk(n, 1600, 1200) for n in range(3)])
    server.fetch({"album": f"{LINK_A}\n", "mode": "sequential"}, {}, ctx={"data_dir": str(tmp_path)})
    assert (tmp_path / f".seq_idx_{server._cache_key(LINK_A)}").read_text() == "0"


def test_several_albums_filter_orientation_and_split(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _cache_named(tmp_path, LINK_A, "Alpha", [_mk("A1", 1600, 1200), _mk("AP", 900, 1600)])
    _cache_named(tmp_path, LINK_B, "Beta", [_mk("BP", 900, 1600)])
    ctx = {"data_dir": str(tmp_path)}
    both = f"{LINK_A}\n{LINK_B}"
    out = server.fetch({"album": both, "orientation": "portrait", "mode": "sequential"}, {}, ctx=ctx)
    assert out["id"] == "idAP" and out["count"] == 2
    none = server.fetch({"album": both, "orientation": "square"}, {}, ctx=ctx)
    assert none["error"] == "No square photos in these albums."
    monkeypatch.setattr(server.random, "randrange", lambda n: 1)  # AP
    split = server.fetch({"album": both, "orientation": "splitview"}, {}, ctx=ctx)
    assert split["id"] == "idAP"
    assert split["url2"] == server._proxy_url(LINK_B, {"id": "idBP"}, None)


def test_pin_finds_a_photo_in_the_second_album(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _cache_named(tmp_path, LINK_A, "Alpha", [_mk("A1", 1600, 1200)])
    _cache_named(tmp_path, LINK_B, "Beta", [_mk("B1", 1600, 1200)])
    out = server.fetch({"album": f"{LINK_A}\n{LINK_B}", "pinned_asset": "idB1"}, {}, ctx={"data_dir": str(tmp_path)})
    assert out["id"] == "idB1" and out["stream"] == "Beta" and out["index"] == 2 and out["count"] == 2
    assert out["url"] == server._proxy_url(LINK_B, {"id": "idB1"}, None)


def test_lineups_list_the_union_once(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    shared = _mk("S", 1600, 1200)
    _cache_named(tmp_path, LINK_A, "Alpha", [_mk("A1", 1600, 1200), shared])
    _cache_named(tmp_path, LINK_B, "Beta", [shared, _mk("B1", 1600, 1200)])
    ctx = {"data_dir": str(tmp_path)}
    opts = {"album": f"{LINK_A}\n{LINK_B}"}
    items = server.lineup_items(opts, ctx=ctx)
    assert [i["key"] for i in items] == ["idA1", "idS", "idB1"]
    assert items[2]["thumb"] == server._proxy_url(LINK_B, {"id": "idB1"}, (320, 320))
    assert server.lineup_item_count(opts, ctx=ctx) == 3


def test_lineups_skip_an_album_that_will_not_load(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_get_page", lambda url: ("", "", "offline"))
    _cache_named(tmp_path, LINK_A, "Alpha", [_mk("A1", 1600, 1200)])
    ctx = {"data_dir": str(tmp_path)}
    assert server.lineup_item_count({"album": f"{LINK_A}\n{LINK_B}"}, ctx=ctx) == 1


# ----- Auto and Match the frame ---------------------------------------

BOTH = ["landscape", "portrait"]


def _mixed_album(tmp_path):
    photos = [_mk("L1", 1600, 900), _mk("P1", 900, 1600), _mk("S1", 1000, 1000)]
    _cache_album(tmp_path, photos)


def _drawn(tmp_path, options, **ctx):
    """The ids fetch draws over many renders."""
    ctx = {"data_dir": str(tmp_path), **ctx}
    return {server.fetch({"album": LINK, **options}, {}, ctx=ctx)["id"] for _ in range(60)}


def test_auto_on_mixed_frames_matches_the_cell(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _mixed_album(tmp_path)
    opts = {"orientation": "auto"}
    assert _drawn(tmp_path, opts, frame_shapes=BOTH, cell_w=800, cell_h=480) == {"idL1", "idS1"}
    assert _drawn(tmp_path, opts, frame_shapes=BOTH, cell_w=480, cell_h=800) == {"idP1", "idS1"}
    # Unknown cell size: the panel's decides.
    assert _drawn(tmp_path, opts, frame_shapes=BOTH, cell_w=0, cell_h=0, panel_w=480, panel_h=800) == {"idP1", "idS1"}
    # Square cell: no shape to match.
    assert _drawn(tmp_path, opts, frame_shapes=BOTH, cell_w=600, cell_h=600) == {"idL1", "idP1", "idS1"}


def test_auto_is_any_on_one_frame_shape_or_none(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _mixed_album(tmp_path)
    everything = {"idL1", "idP1", "idS1"}
    for opts in ({"orientation": "auto"},):
        assert _drawn(tmp_path, opts, frame_shapes=["landscape"], cell_w=800, cell_h=480) == everything
        assert _drawn(tmp_path, opts, cell_w=800, cell_h=480) == everything


def test_an_unset_orientation_is_any_in_a_render_and_in_lineups(tmp_path, monkeypatch):
    """A cell saved before Auto existed keeps showing every photo on a dashboard
    that is on both frame shapes, and Lineups lists the same set."""
    _no_network(monkeypatch)
    _mixed_album(tmp_path)
    everything = {"idL1", "idP1", "idS1"}
    for w, h in ((800, 480), (480, 800)):
        assert _drawn(tmp_path, {}, frame_shapes=BOTH, cell_w=w, cell_h=h) == everything
        ctx = {"data_dir": str(tmp_path), "frame_shapes": BOTH, "cell_w": w, "cell_h": h}
        assert {i["key"] for i in server.lineup_items({"album": LINK}, ctx=ctx)} == everything


def test_match_the_frame_filters_on_any_frame(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _mixed_album(tmp_path)
    opts = {"orientation": "frame"}
    assert _drawn(tmp_path, opts, cell_w=800, cell_h=480) == {"idL1", "idS1"}
    assert _drawn(tmp_path, opts, frame_shapes=["portrait"], cell_w=480, cell_h=800) == {"idP1", "idS1"}
    out = server.fetch({"album": LINK, **opts}, {}, ctx={"data_dir": str(tmp_path), "cell_w": 800, "cell_h": 480})
    assert out["count"] == 2


def test_match_the_frame_falls_back_to_the_whole_album(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _cache_album(tmp_path, [_mk("P1", 900, 1600), _mk("P2", 900, 1600)])
    for orientation in ("frame", "auto"):
        ctx = {"data_dir": str(tmp_path), "frame_shapes": BOTH, "cell_w": 800, "cell_h": 480}
        out = server.fetch({"album": LINK, "orientation": orientation}, {}, ctx=ctx)
        assert "error" not in out and out["count"] == 2


def test_match_the_frame_keeps_a_sequence_per_frame_shape(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _cache_album(tmp_path, [_mk("L1", 1600, 900), _mk("P1", 900, 1600), _mk("L2", 1600, 900)])
    wide = {"data_dir": str(tmp_path), "cell_w": 800, "cell_h": 480}
    tall = {**wide, "cell_w": 480, "cell_h": 800}
    opts = {"album": LINK, "orientation": "frame", "mode": "sequential"}
    ids = [server.fetch(opts, {}, ctx=c)["id"] for c in (wide, tall, wide, tall)]
    assert ids == ["idL1", "idP1", "idL2", "idP1"]


def test_split_view_is_unchanged_by_frame_shapes(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _mixed_album(tmp_path)
    ctx = {"frame_shapes": BOTH, "cell_w": 800, "cell_h": 480}
    assert _drawn(tmp_path, {"orientation": "splitview"}, **ctx) == {"idL1", "idP1", "idS1"}


def test_lineups_list_only_what_each_frame_is_shown(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _mixed_album(tmp_path)
    wide = {"data_dir": str(tmp_path), "frame_shapes": BOTH, "cell_w": 800, "cell_h": 480}
    tall = {**wide, "cell_w": 480, "cell_h": 800}
    for orientation in ("auto", "frame"):
        opts = {"album": LINK, "orientation": orientation}
        assert [i["key"] for i in server.lineup_items(opts, ctx=wide)] == ["idL1", "idS1"]
        assert [i["key"] for i in server.lineup_items(opts, ctx=tall)] == ["idP1", "idS1"]
        assert server.lineup_item_count(opts, ctx=wide) == 2
    # Any, and a cell that saved no orientation (the default, Any): everything.
    for orientation in ("any", None):
        any_opts = {"album": LINK, "orientation": orientation}
        assert server.lineup_item_count(any_opts, ctx=wide) == 3
        assert server.lineup_item_count(any_opts, ctx=tall) == 3
    one_shape = {**wide, "frame_shapes": ["landscape"]}
    assert server.lineup_item_count({"album": LINK, "orientation": "auto"}, ctx=one_shape) == 3


def test_pinned_photo_ignores_match_the_frame(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    _mixed_album(tmp_path)
    ctx = {"data_dir": str(tmp_path), "cell_w": 800, "cell_h": 480}
    out = server.fetch({"album": LINK, "orientation": "frame", "pinned_asset": "idP1"}, {}, ctx=ctx)
    assert out["id"] == "idP1"


# ----- albums that will not load, and the cap ---------------------------


def _counting_failure(monkeypatch, message="Google returned HTTP 404 for the share link."):
    calls = []

    def get_page(url):
        calls.append(url)
        return "", "", message

    monkeypatch.setattr(server, "_get_page", get_page)
    return calls


def _age(tmp_path, link, seconds):
    path = tmp_path / f"manifest_{server._cache_key(link)}.json"
    then = time.time() - seconds
    os.utime(path, (then, then))


def test_a_failed_refresh_falls_back_to_the_old_manifest(tmp_path, monkeypatch):
    calls = _counting_failure(monkeypatch, "Could not reach Google Photos: offline")
    _cache_named(tmp_path, LINK_A, "Alpha", [_mk("A1", 1600, 1200)])
    _cache_named(tmp_path, LINK_B, "Beta", [_mk("B1", 1600, 1200)])
    _age(tmp_path, LINK_B, server.MANIFEST_TTL_S + 60)
    ctx = {"data_dir": str(tmp_path)}
    seen = {server.fetch({"album": f"{LINK_A}\n{LINK_B}"}, {}, ctx=ctx)["id"] for _ in range(40)}
    assert seen == {"idA1", "idB1"}  # the stale album still shows
    out = server.fetch({"album": f"{LINK_A}\n{LINK_B}"}, {}, ctx=ctx)
    assert out["albums_skipped"] == 0 and out["albums_skipped_reason"] is None
    assert calls == [LINK_B]  # asked once, then left alone
    # A single album too: the old photos rather than an error.
    alone = server.fetch({"album": LINK_B}, {}, ctx=ctx)
    assert alone["id"] == "idB1" and "error" not in alone


def test_skipped_albums_are_reported_in_the_result(tmp_path, monkeypatch):
    _counting_failure(monkeypatch)
    _cache_named(tmp_path, LINK_A, "Alpha", [_mk("A1", 1600, 1200)])
    ctx = {"data_dir": str(tmp_path)}
    gone = "https://photos.app.goo.gl/Gone"
    out = server.fetch({"album": f"{LINK_A}\n{LINK_B}\n{gone}"}, {}, ctx=ctx)
    assert out["id"] == "idA1"
    assert out["albums_skipped"] == 2
    assert "HTTP 404" in out["albums_skipped_reason"]
    pinned = server.fetch(
        {"album": f"{LINK_A}\n{LINK_B}", "pinned_asset": "idA1"}, {}, ctx=ctx
    )
    assert pinned["id"] == "idA1" and pinned["albums_skipped"] == 1
    fine = server.fetch({"album": LINK_A}, {}, ctx=ctx)
    assert fine["albums_skipped"] == 0 and fine["albums_skipped_reason"] is None


def test_a_dead_link_is_not_requested_on_every_render(tmp_path, monkeypatch):
    calls = _counting_failure(monkeypatch)
    _cache_named(tmp_path, LINK_A, "Alpha", [_mk("A1", 1600, 1200)])
    ctx = {"data_dir": str(tmp_path)}
    opts = {"album": f"{LINK_A}\n{LINK_B}"}
    for _ in range(5):
        assert server.fetch(opts, {}, ctx=ctx)["albums_skipped"] == 1
    assert calls == [LINK_B]
    # A fresh render asks again.
    server.fetch(opts, {}, ctx={**ctx, "fresh": True})
    assert calls == [LINK_B, LINK_B]
    # So does a render once the wait is over.
    monkeypatch.setattr(server, "FAILURE_TTL_S", 0)
    server.fetch(opts, {}, ctx=ctx)
    assert calls == [LINK_B, LINK_B, LINK_B]


def test_a_link_that_loads_again_is_no_longer_held_back(tmp_path, monkeypatch):
    _counting_failure(monkeypatch)
    ctx = {"data_dir": str(tmp_path)}
    assert server.fetch({"album": LINK_B}, {}, ctx=ctx)["url"] is None
    monkeypatch.setattr(server, "_get_page", lambda url: (SAMPLE_PAGE, url, None))
    held = server.fetch({"album": LINK_B}, {}, ctx=ctx)
    assert held["url"] is None and "HTTP 404" in held["error"]
    again = server.fetch({"album": LINK_B}, {}, ctx={**ctx, "fresh": True})
    assert again["url"] and (str(tmp_path), LINK_B) not in server._FAILED


def test_an_old_schema_manifest_is_read_afresh_and_is_no_fallback(tmp_path, monkeypatch):
    assert server.MANIFEST_SCHEMA == 5  # the manifest keeps the link's key
    old = {"schema": 4, "album": "Old", "photos": [_mk("O1", 1600, 1200)], "fetched_at": 0}
    server._write_cache(tmp_path / f"manifest_{server._cache_key(LINK_A)}.json", old)
    calls = _counting_failure(monkeypatch)
    out = server.fetch({"album": LINK_A}, {}, ctx={"data_dir": str(tmp_path)})
    assert calls == [LINK_A] and out["url"] is None


def test_the_regex_fallback_keeps_the_content_hash():
    page = (
        '[["AF1QipPY5sWHzRcBbIjsO4oAJveQm2AFvxA8o_sbf2Jo",'
        '["https://lh3.googleusercontent.com/pw/AP1GczN3REph",4032,2268,'
        "null,null,null,null,null,[null,null,1],[9073751]],"
        '1735427730483,"T1TGVJ9_fE_p-Bv0MvMfSVrnW-Q",39600000]]'
    )
    assert server._parse_photos(page)[0]["dedup_key"] == "T1TGVJ9_fE_p-Bv0MvMfSVrnW-Q"
    # No hash after the timestamp (or one too short to be a hash): no key.
    assert all("dedup_key" not in p for p in server._parse_photos(SAMPLE_PAGE))


def test_a_cell_mixes_at_most_ten_albums(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    links = [f"https://photos.app.goo.gl/Album{n}" for n in range(11)]
    for link in links:
        _cache_named(tmp_path, link, "T", [_mk(link[-2:], 1600, 1200)])
    ctx = {"data_dir": str(tmp_path)}
    over = server.fetch({"album": "\n".join(links)}, {}, ctx=ctx)
    assert over["url"] is None
    assert "11 albums" in over["error"] and "at most 10" in over["error"]
    assert server.lineup_items({"album": "\n".join(links)}, ctx=ctx) == []
    # Ten is fine, and a repeated link does not count twice.
    ten = server.fetch({"album": "\n".join(links[:10] + links[:1])}, {}, ctx=ctx)
    assert ten["url"] and ten["count"] == 10


# ----- the place a photo was taken ------------------------------------

# One photo's details as the info request returns them, cut to what matters:
# the place name sits at [13][2][0][1][0][0].
def _info(pid, place=None):
    info = [pid, "", "IMG_0001.jpg", 1735427730483, 39600000, 1877493, 4032, 2268] + [None] * 26
    if place is not None:
        info[9] = [None, [[-338000000, 1512000000], True, None, 2], None]
        info[13] = [None, None, [[None, [[place, None, 1]]]]]
    return info


def _place_cell(tmp_path, monkeypatch, answers):
    """A cached one-album cell and a stand-in for the place request that
    answers from ``answers`` and records each photo it was asked about."""
    _no_network(monkeypatch)
    photos = server._parse_photos(SAMPLE_PAGE)
    manifest = {"schema": server.MANIFEST_SCHEMA, "album": "Cached", "key": "KEY",
                "photos": photos, "fetched_at": 0}
    server._write_cache(tmp_path / f"manifest_{server._cache_key(LINK)}.json", manifest)
    asked = []

    def fake(photo_id, auth_key):
        asked.append((photo_id, auth_key))
        return answers.get(photo_id)

    monkeypatch.setattr(server, "_fetch_place", fake)
    server._PLACE_FAILED.clear()
    return asked


def test_place_is_read_from_a_photos_details():
    assert server._place_from_info(_info("id1", "Lakeside  NSW")) == "Lakeside NSW"
    assert server._place_from_info(_info("id1")) == ""
    for odd in (None, [], "x", [None] * 14, _info("id1")[:10]):
        assert server._place_from_info(odd) == ""
    long = server._place_from_info(_info("id1", "x" * 500))
    assert len(long) == server.PLACE_MAX_LEN


def test_location_is_not_asked_for_unless_the_caption_shows_it(tmp_path, monkeypatch):
    asked = _place_cell(tmp_path, monkeypatch, {"AF1QipAbc-123": "Lakeside"})
    ctx = {"data_dir": str(tmp_path)}
    base = {"album": LINK, "mode": "sequential"}
    for opts in (
        {},
        {"show_location": False},
        {"show_location": True, "show_caption": False},
        {"show_location": True, "orientation": "splitview"},
    ):
        out = server.fetch({**base, **opts}, {}, ctx=ctx)
        assert out["url"] and out["location"] is None
    assert asked == []


def test_location_is_asked_once_for_each_photo(tmp_path, monkeypatch):
    asked = _place_cell(tmp_path, monkeypatch, {"AF1QipAbc-123": "Lakeside", "AF1QipDef_456": ""})
    ctx = {"data_dir": str(tmp_path)}
    opts = {"album": LINK, "mode": "sequential", "show_location": True}
    seen = [server.fetch(opts, {}, ctx=ctx)["location"] for _ in range(4)]
    # Two photos, shown twice each: a place and a photo with none, one
    # request apiece, with the link's key.
    assert seen == ["Lakeside", None, "Lakeside", None]
    assert asked == [("AF1QipAbc-123", "KEY"), ("AF1QipDef_456", "KEY")]


def test_a_photo_with_no_place_is_asked_about_again_later(tmp_path, monkeypatch):
    answers = {"AF1QipAbc-123": ""}
    asked = _place_cell(tmp_path, monkeypatch, answers)
    ctx = {"data_dir": str(tmp_path)}
    opts = {"album": LINK, "pinned_asset": "AF1QipAbc-123", "show_location": True}
    assert server.fetch(opts, {}, ctx=ctx)["location"] is None
    answers["AF1QipAbc-123"] = "Lakeside"  # the owner turned sharing on
    assert server.fetch(opts, {}, ctx=ctx)["location"] is None and len(asked) == 1
    # Shorter than the album cache's life, so only the place is asked again.
    monkeypatch.setattr(server, "PLACE_MISS_TTL_S", 60)
    now = time.time()
    monkeypatch.setattr(server.time, "time", lambda: now + 61)
    assert server.fetch(opts, {}, ctx=ctx)["location"] == "Lakeside" and len(asked) == 2


def test_a_failed_place_request_is_not_remembered_and_backs_off(tmp_path, monkeypatch):
    answers = {}  # None: the request failed
    asked = _place_cell(tmp_path, monkeypatch, answers)
    ctx = {"data_dir": str(tmp_path)}
    opts = {"album": LINK, "pinned_asset": "AF1QipAbc-123", "show_location": True}
    out = server.fetch(opts, {}, ctx=ctx)
    assert out["url"] and out["location"] is None  # the photo still shows
    answers["AF1QipAbc-123"] = "Lakeside"
    assert server.fetch(opts, {}, ctx=ctx)["location"] is None and len(asked) == 1
    now = time.time()
    monkeypatch.setattr(server.time, "time", lambda: now + server.FAILURE_TTL_S + 1)
    assert server.fetch(opts, {}, ctx=ctx)["location"] == "Lakeside"
