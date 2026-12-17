"""Download a single TikTok video using yt-dlp's TikTok extractors."""

import logging
from pathlib import Path
from urllib.parse import urlsplit

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from medier.video import VideoError

# Prefer a clean copy with the post's own audio. TikTok's standalone music
# track can differ from the post's audio, so try combined formats before silent ones.
FORMAT = "b[ext=mp4][format_note!*=?watermarked]/b[ext=mp4]/bv*[ext=mp4][format_note!*=?watermarked]/bv*[ext=mp4]"
# Extractor messages may contain signed URLs and user-supplied query parameters.
quiet_logger = logging.Logger(__name__, level=logging.CRITICAL + 1)


def download_tiktok(url: str, folder: Path) -> Path:
    parts = urlsplit(url)
    host = parts.hostname
    if host in {"tiktok.com", "m.tiktok.com"}:
        host = "www.tiktok.com"
    if host not in {"www.tiktok.com", "vm.tiktok.com", "vt.tiktok.com"}:
        raise VideoError("Unsupported TikTok host")
    # Rebuild the URL without credentials, custom ports, or tracking parameters.
    url = parts._replace(scheme="https", netloc=host, query="", fragment="").geturl()
    options = {
        "allowed_extractors": [r"tiktok", r"vm\.tiktok"],
        "format": FORMAT,
        "format_sort": ["vcodec:h264"],
        "logger": quiet_logger,
        "noplaylist": True,
        "outtmpl": str(folder / "source.%(ext)s"),
        "socket_timeout": 15,
        "retries": 2,
        "extractor_retries": 2,
    }
    try:
        with YoutubeDL(options) as downloader:
            downloader.extract_info(url, download=True)
    except DownloadError:
        raise VideoError("TikTok could not provide a downloadable video") from None
    return folder / "source.mp4"
