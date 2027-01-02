import subprocess
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from yt_dlp import YoutubeDL
from yt_dlp.extractor.facebook import FacebookIE
from yt_dlp.networking.exceptions import TransportError
from yt_dlp.utils import DownloadError, ExtractorError

from medier.download import LoginRequired, SiteError
from medier.facebook import download_facebook
from medier.video import VideoError, VideoTooLarge

REEL = "https://www.facebook.com/reel/123"


@pytest.fixture
def facebook(monkeypatch):
    """facebook(hd="h264", sd="h264") serves those formats; None means Facebook doesn't offer it."""

    def serve(skipped=(), **codecs):
        def extract(_self, url):
            assert "v=123" in url
            formats = [{"format_id": f, "url": f"https://example.com/{f}.mp4"} for f, codec in codecs.items() if codec]
            return {"id": "123", "title": "sample", "formats": formats}

        def save(downloader, info):
            if info["format_id"] not in skipped:
                with open(downloader.prepare_filename(info), "w") as output:
                    output.write(codecs[info["format_id"]])

        def ffprobe(command, **_kwargs):
            with open(command[-1]) as video:
                codec = video.read()
            if codec == "unreadable":
                raise subprocess.CalledProcessError(1, "ffprobe")
            return SimpleNamespace(stdout=codec + "\n")

        monkeypatch.setattr(FacebookIE, "_real_extract", extract)
        monkeypatch.setattr(YoutubeDL, "process_info", save)
        monkeypatch.setattr(subprocess, "run", ffprobe)

    return serve


@pytest.mark.parametrize(
    ("codecs", "expected"),
    [
        ({"hd": "h264", "sd": "h264"}, "hd"),
        ({"hd": "vp9", "sd": "h264"}, "sd"),
        ({"hd": "av1", "sd": "h264"}, "sd"),
        ({"hd": None, "sd": "h264"}, "sd"),
        ({"hd": "h264", "sd": None}, "hd"),
        ({"hd": "unreadable", "sd": "h264"}, "sd"),
    ],
)
def test_prefers_hd_unless_iphones_cannot_play_it(facebook, tmp_path, codecs, expected):
    facebook(**codecs)
    assert download_facebook(REEL, tmp_path) == (tmp_path / f"{expected}.mp4", f"https://example.com/{expected}.mp4")


@pytest.mark.parametrize("skipped", [set(), {"sd"}])
def test_fails_when_no_copy_plays_on_iphones(facebook, tmp_path, skipped):
    facebook(hd="vp9", sd="h264" if skipped else None, skipped=skipped)
    with pytest.raises(VideoError, match="no H.264"):
        download_facebook(REEL, tmp_path)


def test_uses_sd_when_hd_is_over_the_limit(facebook, tmp_path):
    facebook(hd="h264", sd="h264", skipped={"hd"})
    assert download_facebook(REEL, tmp_path)[0] == tmp_path / "sd.mp4"


def test_too_large_when_every_copy_is_over_the_limit(facebook, tmp_path):
    facebook(hd="h264", sd="h264", skipped={"hd", "sd"})
    with pytest.raises(VideoTooLarge, match="Direct media link .*https://example.com/sd.mp4"):
        download_facebook(REEL, tmp_path)


@pytest.mark.parametrize(("limit", "expected"), [(3, "sd"), (1, "hd")])
def test_picks_a_copy_that_fits_before_converting(facebook, monkeypatch, tmp_path, limit, expected):
    # The fake HD file holds "h264" (4 bytes) and the SD file "h26" (3 bytes).
    facebook(hd="h264", sd="h26")
    monkeypatch.setattr("medier.facebook._is_h264", lambda _path: True)
    monkeypatch.setattr("medier.facebook.TELEGRAM_VIDEO_LIMIT", limit)
    assert download_facebook(REEL, tmp_path) == (tmp_path / f"{expected}.mp4", f"https://example.com/{expected}.mp4")


@pytest.mark.parametrize(
    "url",
    [
        "https://m.facebook.com/reel/123/?mibextid=tracking",
        "https://web.facebook.com/reels/123",
        "https://user:secret@facebook.com:8443/reel/123#x",
    ],
)
def test_reel_url_forms(facebook, tmp_path, url):
    facebook(hd="h264", sd="h264")
    assert download_facebook(url, tmp_path)[0].is_file()


@pytest.mark.parametrize("kind", ["r", "v"])
def test_share_link_resolves_to_reel(facebook, monkeypatch, tmp_path, kind):
    def redirect(_self, url):
        assert url == f"https://www.facebook.com/share/{kind}/17c4N6YdDc/"
        return nullcontext(SimpleNamespace(url=f"{REEL}/?share_url=tracking"))

    facebook(hd="h264", sd="h264")
    monkeypatch.setattr(YoutubeDL, "urlopen", redirect)
    assert download_facebook(f"https://m.facebook.com/share/{kind}/17c4N6YdDc/?x=1", tmp_path)[0].is_file()


@pytest.mark.parametrize(
    "target",
    [
        "https://www.facebook.com/someone/posts/123",
        "https://www.facebook.com/watch/?v=123",
        "https://example.com/reel/123",
    ],
)
def test_share_link_must_lead_to_a_reel(monkeypatch, tmp_path, target):
    monkeypatch.setattr(YoutubeDL, "urlopen", lambda *_: nullcontext(SimpleNamespace(url=target)))
    monkeypatch.setattr(YoutubeDL, "extract_info", _raise(AssertionError("unexpected request")))
    with pytest.raises(SiteError, match="isn't supported"):
        download_facebook("https://www.facebook.com/share/r/abc/", tmp_path)


@pytest.mark.parametrize(
    "target",
    [
        "https://www.facebook.com/share/r/abc/",  # invalid or expired token: Facebook stays on the share page
        "https://www.facebook.com/login/?next=https%3A%2F%2Fwww.facebook.com%2Freel%2F123",
        "https://m.facebook.com/login.php?next=x",
    ],
)
def test_dead_or_login_walled_share_link_may_be_private_or_removed(monkeypatch, tmp_path, target):
    monkeypatch.setattr(YoutubeDL, "urlopen", lambda *_: nullcontext(SimpleNamespace(url=target)))
    monkeypatch.setattr(YoutubeDL, "extract_info", _raise(AssertionError("unexpected request")))
    with pytest.raises(LoginRequired, match=r"needs a login .*, or it was removed\."):
        download_facebook("https://www.facebook.com/share/r/abc/", tmp_path)


@pytest.mark.parametrize(
    "url",
    ["https://www.facebook.com/someone/posts/123", "https://example.com/reel/123", "https://example.com/share/r/abc"],
)
def test_other_links_are_rejected_without_a_request(monkeypatch, tmp_path, url):
    def no_request(*_args, **_kwargs):
        raise AssertionError("unexpected request")

    monkeypatch.setattr(YoutubeDL, "urlopen", no_request)
    monkeypatch.setattr(YoutubeDL, "extract_info", no_request)
    with pytest.raises(SiteError, match="isn't supported"):
        download_facebook(url, tmp_path)


def _raise(error):
    def fail(*_args, **_kwargs):
        raise error

    return fail


def test_errors_do_not_carry_urls(monkeypatch, tmp_path):
    monkeypatch.setattr(YoutubeDL, "extract_info", _raise(DownloadError("https://example.com/?token=x")))
    monkeypatch.setattr(YoutubeDL, "urlopen", _raise(TransportError("https://example.com/?token=x")))
    for url in (REEL, "https://www.facebook.com/share/r/abc/"):
        with pytest.raises(VideoError) as caught:
            download_facebook(url, tmp_path)
        assert "example.com" not in str(caught.value)


def test_ytdlp_prints_no_urls(monkeypatch, tmp_path, capsys, caplog):
    monkeypatch.setattr(FacebookIE, "_real_extract", _raise(ExtractorError("https://example.com/?token=x")))
    with pytest.raises(VideoError):
        download_facebook(REEL, tmp_path)
    output = capsys.readouterr()
    assert "example.com" not in output.out + output.err + caplog.text
