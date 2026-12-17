from types import SimpleNamespace

import pytest
from yt_dlp import YoutubeDL
from yt_dlp.extractor.tiktok import TikTokIE, TikTokVMIE

from medier.tiktok import download_tiktok

VIDEO_URL = "https://www.tiktok.com/@example/video/123"


@pytest.mark.parametrize("host", ["vm.tiktok.com", "vt.tiktok.com"])
@pytest.mark.parametrize("has_clean_format", [True, False])
def test_short_link_selects_clean_video_or_watermarked_fallback(monkeypatch, tmp_path, host, has_clean_format):
    def redirect(_self, request, *_args, **_kwargs):
        assert request.url == f"https://{host}/ZMabc/"
        return SimpleNamespace(url=VIDEO_URL)

    def extract(_self, url):
        assert url == VIDEO_URL
        formats = [
            {
                "format_id": "download",
                "format_note": "Download video, watermarked",
                "url": "https://example.com/watermarked.mp4",
                "ext": "mp4",
                "acodec": "aac",
                "vcodec": "h264",
                "height": 1080,
            },
        ]
        if has_clean_format:
            formats.append(
                {
                    "format_id": "play",
                    "url": "https://example.com/clean.mp4",
                    "ext": "mp4",
                    "acodec": "aac",
                    "vcodec": "h264",
                    "height": 720,
                }
            )
        return {"id": "123", "title": "sample", "formats": formats}

    def save(downloader, info):
        assert info["format_id"] == ("play" if has_clean_format else "download")
        output = tmp_path / "source.mp4"
        assert downloader.prepare_filename(info) == str(output)
        output.write_bytes(b"video")

    monkeypatch.setattr(TikTokVMIE, "_request_webpage", redirect)
    monkeypatch.setattr(TikTokIE, "_real_extract", extract)
    monkeypatch.setattr(YoutubeDL, "process_info", save)
    path = download_tiktok(f"https://{host}/ZMabc/?tracking=example", tmp_path)
    assert path.read_bytes() == b"video"
