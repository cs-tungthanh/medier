from types import SimpleNamespace

import pytest
from yt_dlp import YoutubeDL
from yt_dlp.extractor.tiktok import TikTokIE, TikTokVMIE

from medier.compress import SOURCE_LIMIT
from medier.tiktok import Slideshow, download_tiktok

VIDEO_URL = "https://www.tiktok.com/@example/video/123"


@pytest.mark.parametrize("host", ["vm.tiktok.com", "vt.tiktok.com"])
@pytest.mark.parametrize(
    ("clean_audio", "has_watermarked", "expected_format"),
    [("aac", True, "play"), (None, True, "download"), ("none", True, "download"), ("none", False, "play")],
)
def test_short_link_prefers_video_with_post_audio(
    monkeypatch, tmp_path, host, clean_audio, has_watermarked, expected_format
):
    def redirect(_self, request, *_args, **_kwargs):
        assert request.url == f"https://{host}/ZMabc/"
        return SimpleNamespace(url=VIDEO_URL)

    def extract(_self, url):
        assert url == VIDEO_URL
        formats = [
            {
                "format_id": "audio",
                "url": "https://example.com/standalone-track.m4a",
                "ext": "m4a",
                "acodec": "aac",
                "vcodec": "none",
            },
        ]
        if has_watermarked:
            formats.append(
                {
                    "format_id": "download",
                    "format_note": "Download video, watermarked",
                    "url": "https://example.com/watermarked.mp4",
                    "ext": "mp4",
                    "acodec": "aac",
                    "vcodec": "h264",
                    "height": 1080,
                }
            )
        if clean_audio is not None:
            formats.append(
                {
                    "format_id": "play",
                    "url": "https://example.com/clean.mp4",
                    "ext": "mp4",
                    "acodec": clean_audio,
                    "vcodec": "h264",
                    "height": 720,
                }
            )
        return {"id": "123", "title": "sample", "formats": formats}

    def save(downloader, info):
        assert info["format_id"] == expected_format
        assert downloader.params.get("max_filesize") == SOURCE_LIMIT
        output = tmp_path / "source.mp4"
        assert downloader.prepare_filename(info) == str(output)
        output.write_bytes(b"video")

    monkeypatch.setattr(TikTokVMIE, "_request_webpage", redirect)
    monkeypatch.setattr(TikTokIE, "_real_extract", extract)
    monkeypatch.setattr(YoutubeDL, "process_info", save)
    path, link = download_tiktok(f"https://{host}/ZMabc/?tracking=example", tmp_path)
    assert link is None
    assert path.read_bytes() == b"video"


@pytest.mark.parametrize("host", ["www.tiktok.com", "tiktok.com", "m.tiktok.com"])
def test_direct_photo_link_is_a_slideshow(tmp_path, host):
    # No network: yt-dlp has no extractor for photo posts, so they must not reach it.
    with pytest.raises(Slideshow) as caught:
        download_tiktok(f"https://{host}/@user.name/photo/123?is_from_webapp=1", tmp_path)
    assert caught.value.url == "https://www.tiktok.com/@user.name/photo/123"


@pytest.mark.parametrize("host", ["vm.tiktok.com", "vt.tiktok.com"])
# TikTok really redirects short links to photo posts with an empty username.
@pytest.mark.parametrize("user", ["@", "@user"])
def test_short_link_to_photo_post_is_a_slideshow(monkeypatch, tmp_path, host, user):
    target = f"https://www.tiktok.com/{user}/photo/123"
    monkeypatch.setattr(
        TikTokVMIE, "_request_webpage", lambda *_a, **_kw: SimpleNamespace(url=f"{target}?_r=1&_t=example")
    )
    with pytest.raises(Slideshow) as caught:
        download_tiktok(f"https://{host}/ZMabc/", tmp_path)
    assert caught.value.url == target
