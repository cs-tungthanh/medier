import asyncio
import io
import json
import logging
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from yt_dlp.networking.exceptions import HTTPError, TransportError
from yt_dlp.utils import DownloadError

from medier import download
from medier.download import (
    DownloadFailed,
    Kind,
    LoginRequired,
    TooLarge,
    _downloaded_video,
    _fetch,
    _fetch_ytdlp,
    best_photo_url,
    extractor_error,
    fetch,
    photo_kind,
    redact,
)


def test_best_photo_url_takes_last_thumbnail():
    info = {"thumbnails": [{"url": "s150"}, {"url": "s640"}, {"url": "original"}]}
    assert best_photo_url(info) == "original"


def test_best_photo_url_falls_back_to_thumbnail_field():
    assert best_photo_url({"thumbnails": [{"id": "0"}], "thumbnail": "only"}) == "only"
    assert best_photo_url({}) is None


def test_downloaded_video_uses_reported_values_when_probe_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(download, "probe", lambda path: (None, None, None))
    path = tmp_path / "v.mp4"
    path.write_bytes(b"x" * 10)
    entry = {"requested_downloads": [{"filepath": str(path)}], "width": 720, "height": 1280, "duration": 14.6}
    media = _downloaded_video(entry)
    assert (media.kind, media.width, media.height, media.duration) == (Kind.VIDEO, 720, 1280, 15)


def test_downloaded_video_prefers_probed_values(tmp_path, monkeypatch):
    monkeypatch.setattr(download, "probe", lambda path: (1080, 1920, 30))
    path = tmp_path / "v.mp4"
    path.write_bytes(b"x")
    media = _downloaded_video({"requested_downloads": [{"filepath": str(path)}], "width": 720, "duration": None})
    assert (media.width, media.height, media.duration) == (1080, 1920, 30)


def test_probe_on_non_video_returns_nones(tmp_path):
    path = tmp_path / "not-a-video.mp4"
    path.write_bytes(b"garbage")
    assert download.probe(path) == (None, None, None)


def test_downloaded_video_missing_file(tmp_path):
    assert _downloaded_video({"requested_downloads": [{"filepath": str(tmp_path / "nope.mp4")}]}) is None
    assert _downloaded_video({}) is None


def test_downloaded_video_too_large(tmp_path, monkeypatch):
    monkeypatch.setattr(download, "MAX_UPLOAD_BYTES", 5)
    path = tmp_path / "v.mp4"
    path.write_bytes(b"x" * 10)
    with pytest.raises(TooLarge):
        _downloaded_video({"requested_downloads": [{"filepath": str(path)}]})


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("ERROR: This content is only available for registered users", "needs a login"),
        ("ERROR: You have exceeded the rate-limit", "rate-limiting"),
        # yt-dlp's exact login redirect: it mentions a rate limit, but only a login (cookie retry) gets past it.
        (
            "ERROR: [Instagram] Cxyz: The webpage request was redirected to the login page. You have exceeded the "
            "rate-limit for accessing posts anonymously. Use --cookies-from-browser or --cookies",
            "needs a login",
        ),
        ("HTTP Error 503: Service Unavailable", "Couldn't download"),
        ("Requested format is not available. Use --list-formats", "Couldn't download"),
        ("This video is not available from your location due to geo restriction", "Couldn't download"),
        ("ERROR: HTTP Error 404: Not Found", "doesn't exist"),
        ("ERROR: something else", "Couldn't download"),
    ],
)
def test_error_messages(error, expected):
    assert expected in str(extractor_error(error))


# --- _fetch orchestration with a fake YoutubeDL ---------------------------------------------------


VIDEO_POST = {"id": "reel1", "channel": "someone", "formats": [{"format_id": "0"}], "duration": 9.6}
PHOTO_POST = {
    "id": "photo1",
    "channel": "someone",
    "thumbnails": [{"url": "small"}, {"url": "https://cdn/original.jpg"}],
}


class FakeResponse(io.BytesIO):
    pass


def fake_ydl(monkeypatch, *, info, process=None, photo=b"jpeg-bytes", extract_error=None, photo_error=None):
    """Replace yt_dlp.YoutubeDL; returns a dict that records what was called."""
    calls = {"process": 0, "urlopen": []}

    class FakeYDL:
        def __init__(self, opts):
            self.workdir = Path(opts["outtmpl"]).parent
            calls["opts"] = opts

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download, process):
            assert (download, process) == (False, False), "must read the post once, unprocessed"
            calls["extract"] = url
            if extract_error:
                raise extract_error
            return info

        def process_ie_result(self, entry, download):
            calls["process"] += 1
            if process:
                return process(self.workdir, entry)
            return entry

        def urlopen(self, url):
            calls["urlopen"].append(url)
            if photo_error:
                raise photo_error
            response = FakeResponse(photo)
            response.url = "https://www.instagram.com/p/c/?igsh=test"
            return response

    monkeypatch.setattr(download.yt_dlp, "YoutubeDL", FakeYDL)
    monkeypatch.setattr(download, "probe", lambda path: (720, 1280, 10))
    return calls


def _write_video(workdir, entry):
    path = workdir / "reel1.mp4"
    path.write_bytes(b"mp4")
    return {**entry, "requested_downloads": [{"filepath": str(path)}]}


def test_fetch_video(monkeypatch, tmp_path):
    calls = fake_ydl(monkeypatch, info=VIDEO_POST, process=_write_video)
    post = _fetch("https://www.instagram.com/reel/reel1/", tmp_path)
    assert calls["process"] == 1 and calls["urlopen"] == []
    [media] = post.files
    assert (media.kind, media.path.name, media.duration, post.uploader) == (Kind.VIDEO, "reel1.mp4", 10, "someone")


def test_fetch_video_skipped_for_size(monkeypatch, tmp_path):
    fake_ydl(monkeypatch, info=VIDEO_POST, process=lambda workdir, entry: {**entry, "requested_downloads": []})
    with pytest.raises(TooLarge):
        _fetch("https://www.instagram.com/reel/reel1/", tmp_path)


def test_fetch_photo(monkeypatch, tmp_path):
    calls = fake_ydl(monkeypatch, info=PHOTO_POST)
    post = _fetch_ytdlp("https://www.instagram.com/p/photo1/", tmp_path)
    assert calls["process"] == 0, "photo posts must not go through yt-dlp's download step"
    assert calls["urlopen"] == ["https://cdn/original.jpg"]
    [media] = post.files
    assert (media.kind, media.path.read_bytes(), media.width, media.height) == (Kind.PHOTO, b"jpeg-bytes", 720, 1280)


def gallery(monkeypatch, messages, path="/p/c/"):
    def run(command, **kwargs):
        assert "--config-ignore" in command and "--dump-json" in command
        assert command[-1] == "https://www.instagram.com" + path
        return SimpleNamespace(stdout=json.dumps(messages))

    monkeypatch.setattr(download.subprocess, "run", run)


@pytest.mark.parametrize("count", [1, 3, 12])
def test_gallery_post_in_source_order(monkeypatch, tmp_path, count):
    calls = fake_ydl(monkeypatch, info=None)
    urls = [f"https://cdn/{i}" for i in range(count)]
    meta = {"count": count, "username": "owner", "description": "caption"}
    gallery(
        monkeypatch,
        [[2, meta], *[[3, url, dict(meta, video_url=url if i % 2 else None)] for i, url in enumerate(urls)]],
    )
    post = download._gallery_post("https://www.instagram.com/p/c/", tmp_path)
    assert calls["urlopen"] == urls
    assert (post.uploader, post.caption) == ("owner", "caption")
    assert [file.kind for file in post.files] == [Kind.VIDEO if i % 2 else Kind.PHOTO for i in range(count)]
    assert len({file.path for file in post.files}) == count


@pytest.mark.parametrize(
    ("messages", "error"),
    [
        ([[-1, {"message": "login required"}]], "needs a login"),
        ([[3, "https://cdn/1", {"count": 2}]], "entire carousel"),
        ([], "Couldn't find"),
    ],
)
def test_gallery_failure(monkeypatch, tmp_path, messages, error):
    fake_ydl(monkeypatch, info=None, extract_error=DownloadError("login required"))
    gallery(monkeypatch, messages)
    with pytest.raises(DownloadFailed, match=error):
        download._gallery_post("https://www.instagram.com/p/c/", tmp_path)


def test_fetch_large_photo_becomes_document(monkeypatch, tmp_path):
    monkeypatch.setattr(download, "MAX_PHOTO_BYTES", 5)
    fake_ydl(monkeypatch, info=PHOTO_POST, photo=b"x" * 6)
    assert _fetch_ytdlp("https://www.instagram.com/p/photo1/", tmp_path).files[0].kind is Kind.DOCUMENT


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (HTTPError(type("R", (), {"status": 404, "reason": "Not Found", "headers": {}, "url": "u"})()), "no longer"),
        (HTTPError(type("R", (), {"status": 500, "reason": "Server", "headers": {}, "url": "u"})()), "Try again"),
        (TransportError("timed out"), "Try again"),
        (TimeoutError("timed out"), "Try again"),
    ],
)
def test_fetch_photo_network_errors_become_download_failed(monkeypatch, tmp_path, error, message):
    fake_ydl(monkeypatch, info=PHOTO_POST, photo_error=error)
    with pytest.raises(DownloadFailed, match=message):
        _fetch_ytdlp("https://www.instagram.com/p/photo1/", tmp_path)


def test_fetch_ytdlp_error_is_explained(monkeypatch, tmp_path):
    fake_ydl(
        monkeypatch,
        info=None,
        extract_error=DownloadError("ERROR: This content is only available for registered users"),
    )
    with pytest.raises(DownloadFailed, match="needs a login"):
        _fetch_ytdlp("https://www.instagram.com/p/private/", tmp_path)


def test_fetch_post_without_media(monkeypatch, tmp_path):
    fake_ydl(monkeypatch, info={"id": "x"})
    with pytest.raises(DownloadFailed, match="Couldn't find"):
        _fetch_ytdlp("https://www.instagram.com/p/x/", tmp_path)


# --- limits, cancellation, redaction --------------------------------------------------------------


@pytest.mark.parametrize(
    ("size", "width", "height", "kind"),
    [
        (1_000_000, 1080, 1350, Kind.PHOTO),
        (11 * 1024 * 1024, 1080, 1350, Kind.DOCUMENT),
        (1_000_000, 6000, 5000, Kind.DOCUMENT),  # width + height > 10000
        (1_000_000, 100, 2100, Kind.DOCUMENT),  # ratio 21 > 20
        (1_000_000, None, None, Kind.PHOTO),  # unknown size: try as photo
    ],
)
def test_photo_kind(size, width, height, kind):
    assert photo_kind(size, width, height) is kind


async def test_cancelled_fetch_waits_for_worker(monkeypatch, tmp_path):
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def slow_fetch(url, workdir, browser):
        started.set()
        release.wait(5)
        finished.set()

    monkeypatch.setattr(download, "_fetch", slow_fetch)
    task = asyncio.create_task(fetch("u", tmp_path))
    await asyncio.to_thread(started.wait, 5)
    task.cancel()
    await asyncio.sleep(0.05)
    assert not task.done(), "fetch must not return while the worker thread is still running"
    task.cancel()  # a second cancellation must not abandon the worker either
    await asyncio.sleep(0.05)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.is_set()


def test_redact():
    text = "ERROR: Unable to download https://scontent.cdninstagram.com/v/x.jpg?token=SECRET&oh=1 (HTTP 403)"
    assert redact(text) == "ERROR: Unable to download <url> (HTTP 403)"


def test_ytdlp_logger_redacts_urls(caplog):
    caplog.set_level(logging.DEBUG, logger="medier.download")
    logger = download._YtDlpLogger()
    logger.warning("fetching https://www.instagram.com/p/x/?igsh=SECRET")
    logger.error("ERROR: failed https://cdn/x?token=SECRET")
    assert "SECRET" not in caplog.text and caplog.text.count("<url>") == 2


def test_playlist_does_not_expand_profile(monkeypatch, tmp_path):
    fake_ydl(monkeypatch, info={"entries": [PHOTO_POST, VIDEO_POST]})
    with pytest.raises(DownloadFailed, match="individual"):
        _fetch("https://www.instagram.com/owner/", tmp_path)
    with pytest.raises(DownloadFailed, match="individual"):
        _fetch_ytdlp("https://www.instagram.com/owner/tagged/", tmp_path)


@pytest.mark.parametrize("path", ["", "/", "/owner", "/owner.name/"])
def test_profile_link_is_unsupported_without_a_request(monkeypatch, tmp_path, path):
    monkeypatch.setattr(download.yt_dlp, "YoutubeDL", lambda *_a, **_kw: pytest.fail("unexpected request"))
    with pytest.raises(DownloadFailed, match="isn't supported"):
        _fetch("https://www.instagram.com" + path, tmp_path)


def test_gallery_video_over_limit(monkeypatch, tmp_path):
    fake_ydl(monkeypatch, info=None)
    monkeypatch.setattr(download, "MAX_UPLOAD_BYTES", 5)
    gallery(monkeypatch, [[3, "https://cdn/v.mp4", {"count": 1, "video_url": "https://cdn/v.mp4"}]])
    with pytest.raises(TooLarge, match="video"):
        download._gallery_post("https://www.instagram.com/p/c/", tmp_path)


@pytest.mark.parametrize("count", [1, 3])
def test_real_gallery_dl_music_post(monkeypatch, tmp_path, count):
    calls = fake_ydl(monkeypatch, info=None)
    # Run the installed CLI with its real parser and JSON serialization, offline.
    script = """
import gallery_dl
from gallery_dl.extractor.instagram import InstagramPostExtractor, InstagramAPI

def photo(i):
    image = {"url": f"https://cdn/{i}.jpg", "width": 720, "height": 900}
    return {"pk": i, "image_versions2": {"candidates": [image]}}

post = dict(photo(1), code="c", taken_at=1700000000, caption={"text": "music"})
post["music_metadata"] = {"music_info": {"music_asset_info": {"progressive_download_url": "https://cdn/music.m4a"}}}
if COUNT > 1:
    post["carousel_media"] = [photo(i+1) for i in range(COUNT)]
InstagramPostExtractor.login = lambda self: None
InstagramAPI.media = lambda self, shortcode: [post]
gallery_dl.main()
"""
    run = download.subprocess.run

    def offline(command, **kwargs):
        assert command[1:3] == ["-m", "gallery_dl"]
        result = run([command[0], "-c", f"COUNT={count}\n" + script, *command[3:]], **kwargs)
        assert json.loads(result.stdout)[0][1]["count"] == count + 1
        return result

    monkeypatch.setattr(download.subprocess, "run", offline)
    post = download._gallery_post("https://www.instagram.com/p/c/", tmp_path)
    assert post.caption == "music"
    assert calls["urlopen"] == [f"https://cdn/{i + 1}.jpg" for i in range(count)]


@pytest.mark.parametrize("path", ["/share/abc/", "/share/p/abc/"])
def test_gallery_routes(monkeypatch, tmp_path, path):
    calls = fake_ydl(monkeypatch, info={"entries": [PHOTO_POST]})
    gallery(monkeypatch, [[3, "https://cdn/a", {"count": 1}]], path)
    download._gallery_post(f"https://www.instagram.com{path}", tmp_path)
    assert calls["urlopen"] == ["https://cdn/a"]


def test_partial_carousel(monkeypatch, tmp_path):
    calls = fake_ydl(monkeypatch, info=None)
    urls = [f"https://cdn/{i}" for i in range(3)]
    gallery(monkeypatch, [[3, url, {"count": 3}] for url in urls])

    def open_item(self, url):
        calls["urlopen"].append(url)
        if url == urls[1]:
            raise TransportError("timed out")
        return FakeResponse(url.encode())

    monkeypatch.setattr(download.yt_dlp.YoutubeDL, "urlopen", open_item)
    post = download._gallery_post("https://www.instagram.com/p/c/", tmp_path)
    assert [item.path.read_text() for item in post.files] == [urls[0], urls[2]]
    assert post.skipped == ("Item 2 skipped: Couldn't download the photo. Try again later.",)


def test_no_successful_downloads(monkeypatch, tmp_path):
    fake_ydl(monkeypatch, info=None, photo_error=TimeoutError())
    gallery(monkeypatch, [[3, f"https://cdn/{i}", {"count": 2}] for i in range(2)])
    with pytest.raises(DownloadFailed, match=r"Item 1 skipped:.*\nItem 2 skipped:"):
        download._gallery_post("https://www.instagram.com/p/c/", tmp_path)


def test_gallery_deleted_post(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    gallery(monkeypatch, [[-1, {"error": "NotFoundError", "message": "Requested post could not be found"}]])
    with pytest.raises(DownloadFailed, match="removed"):
        download._gallery_post("https://www.instagram.com/p/c/", tmp_path)
    assert "NotFoundError" in caplog.text


REFUSAL = "'401 Unauthorized' for 'https://www.instagram.com/api/v1/media/4047573901575806577/info/'"


@pytest.mark.parametrize(
    "error",
    [
        REFUSAL,
        "401",
        "Unauthorized",
        "Instagram sent an empty media response. Check if this post is accessible in your browser "
        "without being logged-in. If it is not, then use --cookies",
        "This content isn't available to everyone: It can't be seen by certain audiences.",
        "Restricted Video: You must be 18 years old or over to see this video. "
        "Use --cookies-from-browser or --cookies for the authentication.",
    ],
)
def test_login_errors(error):
    assert "needs a login" in str(extractor_error(error))


@pytest.mark.parametrize(
    "error",
    [
        "[Instagram] x: Instagram sent an empty media response. Check if this post is accessible in your browser "
        "without being logged-in",
        "[facebook] 1: No video found. Check if this post is accessible in your browser without being logged-in",
    ],
)
def test_ambiguous_login_errors_mention_removal(error):
    assert str(extractor_error(error)).endswith("(private or audience-restricted), or it was removed.")


def test_status_codes_inside_ids_are_ignored():
    assert str(extractor_error("Error reading 4047573901575806577")) == str(extractor_error("unknown"))
    assert str(extractor_error("Error reading https://instagram.com/p/404/")) == str(extractor_error("unknown"))


@pytest.mark.parametrize("path", ["/p/c/", "/share/abc/", "/share/p/abc/"])
def test_public_album_skips_gallery(monkeypatch, tmp_path, path):
    monkeypatch.setattr(download.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected gallery"))
    entries = [PHOTO_POST, VIDEO_POST, {"thumbnail": "https://cdn/last.jpg"}]
    calls = fake_ydl(
        monkeypatch, info={"entries": iter(entries), "channel": "owner", "description": "caption"}, process=_write_video
    )
    post = _fetch("https://www.instagram.com" + path, tmp_path)
    assert calls["extract"] == "https://www.instagram.com/p/c/"
    assert [item.kind for item in post.files] == [Kind.PHOTO, Kind.VIDEO, Kind.PHOTO]
    assert len({item.path for item in post.files}) == 3
    assert (post.uploader, post.caption) == ("owner", "caption")


def test_reel_playlist_preserves_partial_downloads(monkeypatch, tmp_path):
    calls = fake_ydl(monkeypatch, info={"entries": [PHOTO_POST, None, {"thumbnail": "https://cdn/last.jpg"}]})
    post = _fetch("https://instagram.com/reel/abc/", tmp_path)
    assert calls["urlopen"] == ["https://cdn/original.jpg", "https://cdn/last.jpg"]
    assert len(post.files) == 2
    assert post.skipped == ("Item 2 skipped: Couldn't find any photo or video in that post.",)


@pytest.mark.parametrize(
    "target", ["https://example.org/p/c/", "https://instagram.com/user/", "https://instagram.com/share/p/c/"]
)
def test_share_requires_instagram_post(monkeypatch, tmp_path, target):
    gallery(monkeypatch, [[-1, {"message": REFUSAL}]], "/share/abc/")
    calls = fake_ydl(monkeypatch, info=PHOTO_POST)
    response = FakeResponse()
    response.url = target
    monkeypatch.setattr(download.yt_dlp.YoutubeDL, "urlopen", lambda self, url: response)
    with pytest.raises(DownloadFailed, match="original Instagram post"):
        _fetch("https://instagram.com/share/abc/", tmp_path)
    assert "extract" not in calls


def test_retry_reel_with_browser_only_after_login_failure(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="medier.download")
    attempts = []
    fake_ydl(monkeypatch, info=PHOTO_POST)

    def extract(self, url, **kwargs):
        attempts.append(self.cookies)
        if not self.cookies:
            raise DownloadError("Instagram sent an empty media response accessible without being logged-in --cookies")
        return PHOTO_POST

    base = download.yt_dlp.YoutubeDL

    class BrowserYDL(base):
        def __init__(self, options):
            super().__init__(options)
            self.cookies = options.get("cookiefile")

        extract_info = extract

    monkeypatch.setattr(download.yt_dlp, "YoutubeDL", BrowserYDL)
    monkeypatch.setattr(download, "_export_cookies", lambda browser, path: None)
    assert _fetch("https://instagram.com/reel/abc/", tmp_path, "firefox").files
    assert attempts == [None, str(tmp_path / "cookies.txt")]
    assert "Instagram retry with browser cookies" in caplog.messages  # make e2e looks for this


def test_private_album_uses_configured_browser(monkeypatch, tmp_path):
    calls = fake_ydl(monkeypatch, info=None, extract_error=DownloadError("login required"))

    def manifest(command, **kwargs):
        assert command[command.index("--cookies") + 1] == str(tmp_path / "cookies.txt")
        assert command[-1] == "https://www.instagram.com/p/c/"
        return SimpleNamespace(stdout=json.dumps([[3, "https://cdn/a", {"count": 1}]]))

    monkeypatch.setattr(download.subprocess, "run", manifest)
    exported = []
    monkeypatch.setattr(download, "_export_cookies", lambda browser, path: exported.append(browser))
    assert _fetch("https://instagram.com/p/c/?secret", tmp_path, "firefox").files
    assert calls["urlopen"] == ["https://cdn/a"]
    assert exported == ["firefox"]


def test_no_browser_configured(monkeypatch, tmp_path):
    calls = fake_ydl(monkeypatch, info=None, extract_error=DownloadError("login required"))
    monkeypatch.setattr(download.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected gallery"))
    with pytest.raises(DownloadFailed, match="login"):
        _fetch("https://instagram.com/p/c/", tmp_path)
    assert "cookiefile" not in calls["opts"]


@pytest.mark.parametrize("path", ["/reel/abc/", "/share/abc/"])
def test_unreadable_browser_cookies(monkeypatch, tmp_path, path):
    def refused(*args, **kwargs):
        raise download.LoginRequired("refused")

    # The anonymous attempt is refused; the cookie export then rejects the browser name before any request.
    monkeypatch.setattr(download, "_fetch_ytdlp", refused)
    monkeypatch.setattr(download, "_gallery_post", refused)
    with pytest.raises(DownloadFailed, match="couldn't read an Instagram login from the browser"):
        _fetch("https://instagram.com" + path, tmp_path, "nosuchbrowser")


def test_large_video_offers_direct_link(monkeypatch, tmp_path):
    monkeypatch.setattr(download, "MAX_UPLOAD_BYTES", 5)
    monkeypatch.setattr(download, "probe", lambda path: (720, 1280, 800))
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"oversized")
    with pytest.raises(TooLarge, match="https://cdn/clip.mp4"):
        _downloaded_video({"requested_downloads": [{"filepath": str(path), "url": "https://cdn/clip.mp4"}]})


@pytest.mark.parametrize("fits", [True, False])
def test_merged_video_links_a_format_with_sound(monkeypatch, tmp_path, fits):
    monkeypatch.setattr(download, "MAX_UPLOAD_BYTES", 5)
    monkeypatch.setattr(download, "probe", lambda path: (720, 1280, 800))
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"oversized")
    formats = [
        {"format_id": "dash-a", "url": "https://cdn/audio.m4a", "vcodec": "none", "acodec": "mp4a"},
        {"format_id": "1", "url": "https://cdn/progressive.mp4"},
        {"format_id": "dash-v", "url": "https://cdn/video.mp4", "vcodec": "avc1", "acodec": "none"},
    ]
    selected = {"format_id": "dash-v+dash-a", "requested_formats": formats[::2]}
    if fits:
        selected["filepath"] = str(path)
    result = {"formats": formats, "requested_downloads": [selected]}
    monkeypatch.setattr(download.yt_dlp.YoutubeDL, "process_ie_result", lambda self, entry, download: result)
    with download.yt_dlp.YoutubeDL({"quiet": True}) as ydl, pytest.raises(TooLarge) as exc:
        download._yt_item(ydl, {"formats": formats}, tmp_path / "1.jpg")
    assert "https://cdn/progressive.mp4" in str(exc.value)
    assert "dash" not in str(exc.value) and "video.mp4" not in str(exc.value)


def test_merged_video_without_a_format_with_sound_has_no_link():
    # Only the two DASH halves: linking either would give a silent video or an audio-only file.
    formats = [
        {"format_id": "dash-v", "url": "https://cdn/video.mp4", "vcodec": "avc1", "acodec": "none"},
        {"format_id": "dash-a", "url": "https://cdn/audio.m4a", "vcodec": "none", "acodec": "mp4a"},
    ]
    assert download._media_link({"format_id": "dash-v+dash-a"}, formats) == ""


LOGIN_PAGES = [
    "https://www.instagram.com/accounts/login/",
    "https://www.instagram.com/accounts/login/?next=%2Fp%2Fc%2F",
    "https://www.instagram.com/?next=%2Fp%2Fc%2F",
]


def share_redirects(monkeypatch, *, anonymous, logged_in="https://www.instagram.com/p/c/", info=PHOTO_POST):
    """Share links redirect to anonymous or logged_in, by cookie use; returns the cookie file of each resolution."""
    resolutions, exports = [], []
    calls = fake_ydl(monkeypatch, info=info)

    class ShareYDL(download.yt_dlp.YoutubeDL):
        def __init__(self, options):
            super().__init__(options)
            self.cookies = options.get("cookiefile")

        def urlopen(self, url):
            if "/share/" not in url:
                return super().urlopen(url)
            resolutions.append(self.cookies)
            response = FakeResponse()
            response.url = logged_in if self.cookies else anonymous
            return response

    monkeypatch.setattr(download.yt_dlp, "YoutubeDL", ShareYDL)
    monkeypatch.setattr(download, "_export_cookies", lambda browser, path: exports.append(browser))
    return resolutions, exports, calls


@pytest.mark.parametrize("login_page", LOGIN_PAGES)
@pytest.mark.parametrize("path", ["/share/abc/", "/share/p/abc/", "/share/reel/abc/"])
def test_share_login_redirect_retries_once_with_cookies(monkeypatch, tmp_path, path, login_page):
    resolutions, exports, calls = share_redirects(monkeypatch, anonymous=login_page)
    # gallery-dl gets the resolved post: its JSON mode does not follow a share link itself.
    gallery(monkeypatch, [[3, "https://cdn/a", {"count": 1}]])
    assert _fetch("https://instagram.com" + path, tmp_path, "firefox").files
    assert calls["urlopen"] == ["https://cdn/a"]
    assert exports == ["firefox"]
    assert resolutions == [None, str(tmp_path / "cookies.txt")]


def test_share_login_redirect_to_reel_uses_ytdlp_with_cookies(monkeypatch, tmp_path):
    _, _, calls = share_redirects(
        monkeypatch, anonymous=LOGIN_PAGES[0], logged_in="https://www.instagram.com/reel/c/?igsh=x"
    )
    monkeypatch.setattr(download.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected gallery"))
    assert _fetch("https://instagram.com/share/reel/abc/", tmp_path, "firefox").files
    assert calls["extract"] == "https://www.instagram.com/reel/c/"
    assert calls["opts"]["cookiefile"] == str(tmp_path / "cookies.txt")


@pytest.mark.parametrize("login_page", LOGIN_PAGES)
def test_share_login_redirect_without_browser(monkeypatch, tmp_path, login_page):
    resolutions, exports, calls = share_redirects(monkeypatch, anonymous=login_page)
    with pytest.raises(LoginRequired) as refused:
        _fetch("https://instagram.com/share/abc/", tmp_path)
    assert str(refused.value) == download.LOGIN_OR_REMOVED
    assert (resolutions, exports) == ([None], [])
    assert "extract" not in calls


def test_share_login_redirect_with_cookies_too(monkeypatch, tmp_path):
    resolutions, exports, calls = share_redirects(monkeypatch, anonymous=LOGIN_PAGES[0], logged_in=LOGIN_PAGES[1])
    with pytest.raises(LoginRequired) as refused:
        _fetch("https://instagram.com/share/abc/", tmp_path, "firefox")
    assert str(refused.value) == download.LOGIN_OR_REMOVED
    assert (len(resolutions), exports) == (2, ["firefox"])
    assert "extract" not in calls


def test_public_share_link_needs_no_cookies(monkeypatch, tmp_path):
    resolutions, exports, calls = share_redirects(monkeypatch, anonymous="https://www.instagram.com/p/c/?igsh=x")
    assert _fetch("https://instagram.com/share/abc/", tmp_path, "firefox").files
    assert (resolutions, exports) == ([None], [])
    assert calls["extract"] == "https://www.instagram.com/p/c/"


@pytest.mark.parametrize(
    "target", ["https://example.org/accounts/login/", "https://www.instagram.com/user/", "https://www.instagram.com/"]
)
def test_share_failure_other_than_login_skips_cookies(monkeypatch, tmp_path, target):
    resolutions, exports, calls = share_redirects(monkeypatch, anonymous=target)
    monkeypatch.setattr(download.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected gallery"))
    with pytest.raises(DownloadFailed, match="original Instagram post"):
        _fetch("https://instagram.com/share/abc/", tmp_path, "firefox")
    assert (resolutions, exports) == ([None], [])


def test_rate_limit_skips_cookies(monkeypatch, tmp_path):
    fake_ydl(monkeypatch, info=None, extract_error=DownloadError("HTTP Error 429: Too Many Requests"))
    monkeypatch.setattr(download, "_export_cookies", lambda *_: pytest.fail("unexpected cookie export"))
    with pytest.raises(DownloadFailed, match="rate-limiting"):
        _fetch("https://instagram.com/reel/abc/", tmp_path, "firefox")
