"""Download a single TikTok video using yt-dlp's TikTok extractors."""

import logging
import re
from pathlib import Path
from urllib.parse import urlsplit

from yt_dlp import YoutubeDL
from yt_dlp.extractor.tiktok import TikTokVMIE
from yt_dlp.utils import DownloadError

from medier.compress import SOURCE_LIMIT
from medier.download import redact, site_error
from medier.video import VideoError, VideoTooLarge

# Prefer a clean copy with the post's own audio. TikTok's standalone music
# track can differ from the post's audio, so try combined formats before silent ones.
FORMAT = "b[ext=mp4][format_note!*=?watermarked]/b[ext=mp4]/bv*[ext=mp4][format_note!*=?watermarked]/bv*[ext=mp4]"
# Extractor messages may contain signed URLs and user-supplied query parameters.
quiet_logger = logging.Logger(__name__, level=logging.CRITICAL + 1)

log = logging.getLogger(__name__)


class Slideshow(VideoError):
    """A resolved short link points to a photo post."""

    def __init__(self, url: str):
        self.url = url
        super().__init__("TikTok photo post")


def clean_url(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname
    if host in {"tiktok.com", "m.tiktok.com"}:
        host = "www.tiktok.com"
    if host not in {"www.tiktok.com", "vm.tiktok.com", "vt.tiktok.com"}:
        raise VideoError("Unsupported TikTok host")
    # Rebuild the URL without credentials, custom ports, or tracking parameters.
    return parts._replace(scheme="https", netloc=host, query="", fragment="").geturl()


def download_tiktok(url: str, folder: Path) -> tuple[Path, str | None]:
    url = clean_url(url)
    options = {
        "allowed_extractors": [r"tiktok", r"vm\.tiktok"],
        "format": FORMAT,
        "max_filesize": SOURCE_LIMIT,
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
            if TikTokVMIE.suitable(url):
                redirect = downloader.extract_info(url, download=False, process=False)
                url = clean_url(redirect["url"])
            # Short links to photo posts redirect to an empty username: /@/photo/<id>.
            if urlsplit(url).hostname == "www.tiktok.com" and re.fullmatch(
                r"/(?:@[\w.-]*|share)/photo/\d+/?", urlsplit(url).path
            ):
                raise Slideshow(url)
            downloader.extract_info(url, download=True)
    except DownloadError as exc:
        log.info("yt-dlp: %s", redact(str(exc)))
        raise site_error(str(exc)) or VideoError("TikTok could not provide a downloadable video") from None
    source = folder / "source.mp4"
    if not source.is_file():
        # yt-dlp skips files over max_filesize without raising an error.
        raise VideoTooLarge
    # No direct link: TikTok's media URLs only open with the extractor's own cookies.
    return source, None
